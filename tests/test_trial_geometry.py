"""页面坐标与 PDF 矩阵约定。"""

from __future__ import annotations

import pymupdf
from spikes.trial_geometry import (
    IDENTITY,
    Matrix6,
    placed_image_matrix,
    placement_bbox,
    scale_about,
    translation,
    unrotated_display_matrix,
    user_to_pdf,
)


def test_row_vector_product_applies_left_matrix_first() -> None:
    placed = Matrix6(10, 0, 0, 20, 3, 4)
    shift = translation(5, 6)
    assert (placed @ shift).apply(1, 1) == (18, 30)
    assert (shift @ placed).apply(1, 1) != (18, 30)


def test_inverse_and_object_matrix_match_plan_formula() -> None:
    current = Matrix6(340, 0, 0, 240, 80, 372)
    user = translation(60, -40)
    wrapper = object_matrix_without_page(current, user)
    assert _near(wrapper @ current, current @ user)
    assert _near((current @ current.inverse()), IDENTITY)


def test_display_translation_flips_y_on_an_upright_page() -> None:
    with pymupdf.open() as document:
        document.new_page(width=612, height=792)
        pdf_shift = user_to_pdf(document[0], translation(60, 40))
    assert _near(pdf_shift, translation(60, -40))


def test_unrotated_matrix_matches_image_info_for_rotation_and_crop() -> None:
    png = _png()
    crops = (None, pymupdf.Rect(72, 92, 540, 648))
    for rotation in (0, 90, 180, 270):
        for crop in crops:
            with pymupdf.open() as document:
                document.new_page(width=612, height=792)
                if crop is not None:
                    document[0].set_cropbox(crop)
                document[0].insert_image(
                    pymupdf.Rect(80, 100, 180, 160),
                    stream=png,
                    alpha=0,
                    keep_proportion=False,
                )
                if rotation:
                    document[0].set_rotation(rotation)
                page = document[0]
                info = page.get_image_info(xrefs=True)[0]
                content = page.read_contents().decode("latin1")
                numbers = [float(item) for item in content.split("cm")[0].split()[-6:]]
                ctm = Matrix6(*numbers)
                assert _near(unrotated_display_matrix(page).as_tuple(), _upright_matrix(page))
                assert _near(placement_bbox(ctm, page), info["bbox"])
                assert _near(placed_image_matrix(ctm, page).as_tuple(), info["transform"])


def test_scale_about_center_uses_display_coordinates() -> None:
    scaled = scale_about(0.5, 0.5, 250, 300)
    assert _near(scaled.apply(80, 180), (165, 240))
    assert _near(scaled.apply(420, 420), (335, 360))
    assert _near(scaled.apply(250, 300), (250, 300))


def object_matrix_without_page(current: Matrix6, user: Matrix6) -> Matrix6:
    return current @ user @ current.inverse()


def _upright_matrix(page: pymupdf.Page) -> tuple[float, ...]:
    rotation = page.rotation
    if rotation:
        page.set_rotation(0)
    values = tuple(page.transformation_matrix)
    if rotation:
        page.set_rotation(rotation)
    return values


def _near(actual: object, expected: object, tolerance: float = 0.02) -> bool:
    left = tuple(float(item) for item in actual)  # type: ignore[arg-type]
    right = tuple(float(item) for item in expected)  # type: ignore[arg-type]
    return all(abs(a - b) <= tolerance for a, b in zip(left, right, strict=True))


def _png() -> bytes:
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 4, 2), 0)
    pixmap.set_rect(pixmap.irect, (20, 70, 170))
    return pixmap.tobytes("png")
