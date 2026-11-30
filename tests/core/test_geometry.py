"""Exercise the row-vector convention used by PDF content stream matrices."""

from frpdf.core.geometry import IDENTITY_MATRIX, concat_matrix, transform_point, transform_rect


def test_matrix_product_applies_the_left_transform_first() -> None:
    left = (2.0, 1.0, -1.0, 3.0, 4.0, -7.0)
    right = (0.0, 2.0, -3.0, 0.0, -5.0, 11.0)
    point = (-2.0, 5.0)
    combined = concat_matrix(left, right)

    assert combined == (-3.0, 4.0, -9.0, -2.0, 16.0, 19.0)
    assert transform_point(point, combined) == transform_point(transform_point(point, left), right)
    assert transform_point(point, combined) == (-23.0, 1.0)
    assert transform_point(point, concat_matrix(right, left)) != (-23.0, 1.0)
    assert concat_matrix(IDENTITY_MATRIX, combined) == combined
    assert concat_matrix(combined, IDENTITY_MATRIX) == combined


def test_rectangle_bounds_include_all_four_sheared_corners() -> None:
    rect = (-2.0, -3.0, 4.0, 5.0)
    matrix = (0.0, -2.0, -3.0, 1.0, 4.0, -7.0)

    assert transform_rect(rect, matrix) == (-11.0, -18.0, 13.0, 2.0)
    assert transform_rect(rect, IDENTITY_MATRIX) == rect
