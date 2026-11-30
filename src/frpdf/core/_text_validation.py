"""Postconditions for a true PDF text edit, checked before journal commit."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from hashlib import sha256
from math import floor

import pymupdf
from PIL import Image, ImageChops

from frpdf.core.document import RenderedImage
from frpdf.core.geometry import Rect, edit_region_pixels
from frpdf.core.text_model import _TEXT_FLAGS, Point

PIXEL_SCALE = 2.0


@dataclass(frozen=True, slots=True)
class Glyph:
    """One extracted character, with its drawing coordinates and text style."""

    char: str
    start: Point
    box: Rect
    style: tuple[str, float, int, int]


def glyphs(page: pymupdf.Page) -> list[Glyph]:
    """Read positioned characters without synthetic spaces or expanded images."""
    flags = _TEXT_FLAGS | pymupdf.TEXT_INHIBIT_SPACES
    text = page.get_textpage(clip=pymupdf.INFINITE_RECT(), flags=flags).extractRAWDICT()
    return [
        Glyph(
            char["c"],
            tuple(char["origin"]),
            tuple(char["bbox"]),
            (span["font"], round(span["size"], 3), span["color"], span["alpha"]),
        )
        for block in text["blocks"]
        for line in block.get("lines", ())
        for span in line["spans"]
        for char in span["chars"]
        if not char.get("synthetic")
    ]


class Inventory:
    """Match character occurrences by value and coordinates without collapsing duplicates."""

    def __init__(self, entries: list[Glyph]) -> None:
        self.cells: dict[tuple[str, int, int], list[Glyph]] = defaultdict(list)
        for glyph in entries:
            self.cells[glyph.char, floor(glyph.start[0]), floor(glyph.start[1])].append(glyph)
        self.count = len(entries)

    def take(self, expected: Glyph, *, styled: bool) -> Glyph | None:
        """Consume a matching occurrence within half a page point."""
        x, y = expected.start
        for col in range(floor(x - 0.5), floor(x + 0.5) + 1):
            for row in range(floor(y - 0.5), floor(y + 0.5) + 1):
                cell = self.cells.get((expected.char, col, row), ())
                for idx, actual in enumerate(cell):
                    if max(abs(x - actual.start[0]), abs(y - actual.start[1])) > 0.5:
                        continue
                    if styled and (
                        actual.style != expected.style
                        or any(
                            abs(a - b) > 0.5 for a, b in zip(actual.box, expected.box, strict=True)
                        )
                    ):
                        continue
                    self.count -= 1
                    return cell.pop(idx)
        return None


def raster(page: pymupdf.Page) -> Image.Image:
    """Render with the visual regression sampling scale and without annotations."""
    pixmap = page.get_pixmap(
        matrix=pymupdf.Matrix(PIXEL_SCALE, PIXEL_SCALE),
        colorspace=pymupdf.csRGB,
        annots=False,
        alpha=False,
    )
    return Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples_mv)


def outside_unchanged(
    before: Image.Image,
    after: Image.Image,
    bounds: pymupdf.Rect,
    region: Rect,
) -> bool:
    """Detect changes outside the padded union of the old and new text boxes."""
    if before.size != after.size:
        return False
    changed = ImageChops.difference(before, after).getbbox()
    if changed is None:
        return True
    allowed = edit_region_pixels(region, bounds, PIXEL_SCALE)
    return allowed.contains(pymupdf.IRect(changed))


def outside_preview_unchanged(
    before: RenderedImage, after: RenderedImage, bounds: pymupdf.Rect, region: Rect
) -> bool:
    """Compare every RGB byte outside the permitted preview edit rectangle."""
    if (before.width, before.height, before.stride) != (after.width, after.height, after.stride):
        return False
    allowed = edit_region_pixels(region, bounds, PIXEL_SCALE)
    allowed &= pymupdf.IRect(0, 0, before.width, before.height)
    original, current = before.samples, after.samples
    if allowed.is_empty:
        return original == current
    stride = before.stride
    top, bottom = allowed.y0 * stride, allowed.y1 * stride
    if not original.startswith(current[:top]) or not original.endswith(current[bottom:]):
        return False
    left, right = allowed.x0 * 3, allowed.x1 * 3
    for row in range(top, bottom, stride):
        if not original.startswith(current[row : row + left], row) or not original.startswith(
            current[row + right : row + stride], row + right
        ):
            return False
    return True


def _xref(document: pymupdf.Document, owner: int, key: str) -> int | None:
    kind, value = document.xref_get_key(owner, key)
    return int(value.split()[0]) if kind == "xref" else None


def _by_xref(document: pymupdf.Document, ref: int) -> bytes:
    digest = sha256(document.xref_object(ref, compressed=True).encode())
    if document.xref_is_stream(ref):
        digest.update(document.xref_stream_raw(ref))
    return digest.digest()


def snapshot_dependencies(page: pymupdf.Page) -> dict[int, bytes]:
    """Fingerprint existing resources an edit must preserve for other references."""
    document = page.parent
    refs = set(page.get_contents())
    refs.update(item[0] for item in page.get_fonts(full=True) if item[0] > 0)
    refs.update(item[0] for item in page.get_images(full=True) if item[0] > 0)
    forms = {item[0] for item in page.get_xobjects() if item[0] > 0}
    refs.update(forms)
    current = page.xref
    visited = {current}
    while document.xref_get_key(current, "Resources")[0] == "null":
        parent = _xref(document, current, "Parent")
        if parent is None or parent in visited:
            break
        visited.add(parent)
        current = parent
    for key in ("Contents", "Annots"):
        if ref := _xref(document, page.xref, key):
            refs.add(ref)
    for owner in forms | {current}:
        for key in ("Resources", "Resources/Font", "Resources/XObject", "Resources/ExtGState"):
            if ref := _xref(document, owner, key):
                refs.add(ref)
    return {ref: _by_xref(document, ref) for ref in refs}


def dependencies_unchanged(document: pymupdf.Document, before: dict[int, bytes]) -> bool:
    """Confirm that a copy-on-write edit did not modify any original referenced object."""
    return all(_by_xref(document, ref) == digest for ref, digest in before.items())


def stroke_widths(
    page: pymupdf.Page, excluded: set[Point]
) -> Counter[tuple[int, float, float, float]]:
    """Count the effective strokes of untouched glyphs by codepoint and origin."""
    return Counter(
        (point, round(origin[0], 3), round(origin[1], 3), round(span["linewidth"], 3))
        for span in page.get_texttrace()
        if span["type"] == 1
        for point, _, origin, _ in span["chars"]
        if (round(origin[0], 3), round(origin[1], 3)) not in excluded
    )
