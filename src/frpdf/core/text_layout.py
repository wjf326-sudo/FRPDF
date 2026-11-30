"""Lay out styled text in page points without importing Qt."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from math import isfinite

import pymupdf

from frpdf.core.fonts import FontFace
from frpdf.core.geometry import Rect
from frpdf.core.text_model import Align

_TOKENS = re.compile(r"\r\n|[\r\n]|[ \xa0]+|[A-Za-z0-9_.%+/-]+|.", re.DOTALL)


@dataclass(frozen=True, slots=True)
class RunStyle:
    """A resolved face, size in points, RGB color, and optional decorations."""

    font: FontFace
    size: float
    color: int = 0
    bold: bool = False
    italic: bool = False
    underline: bool = False
    strike: bool = False


@dataclass(frozen=True, slots=True)
class StyledText:
    """Text in one style before line breaking."""

    text: str
    style: RunStyle


@dataclass(frozen=True, slots=True)
class PositionedRun:
    """A line fragment with an explicit start and baseline in displayed points."""

    text: str
    style: RunStyle
    x: float
    baseline: float


@dataclass(frozen=True, slots=True)
class _Token:
    text: str
    style: RunStyle
    width: float


def _font(style: RunStyle, fonts: dict[str, pymupdf.Font]) -> pymupdf.Font:
    key = style.font.fingerprint
    if key not in fonts:
        fonts[key] = style.font.mupdf_font()
    return fonts[key]


def _tokens(
    fragments: Sequence[StyledText], width: float, fonts: dict[str, pymupdf.Font]
) -> list[_Token]:
    out = []
    for fragment in fragments:
        size = fragment.style.size
        if not isfinite(size) or size <= 0:
            raise ValueError("文字字号必须为有限的正数")
        font = _font(fragment.style, fonts)
        for value in _TOKENS.findall(fragment.text):
            if value in {"\r", "\n", "\r\n"}:
                out.append(_Token("\n", fragment.style, 0))
                continue
            advance = font.text_length(value, fontsize=size)
            if advance <= width:
                out.append(_Token(value, fragment.style, advance))
            else:
                out.extend(
                    _Token(char, fragment.style, font.text_length(char, fontsize=size))
                    for char in value
                )
    return out


def _line_breaks(tokens: list[_Token], width: float) -> list[tuple[list[_Token], bool]]:
    lines = []
    line: list[_Token] = []
    taken = 0.0
    for tok in tokens:
        if tok.text == "\n":
            lines.append((line, True))
            line, taken = [], 0.0
            continue
        if tok.width > width + 0.001:
            raise ValueError("文字区宽度不足以放入单个字形")
        if line and taken + tok.width > width + 0.001:
            while line and line[-1].text.isspace():
                line.pop()
            lines.append((line, False))
            line, taken = [], 0.0
            if tok.text.isspace():
                continue
        line.append(tok)
        taken += tok.width
    lines.append((line, True))
    return lines


def _place_line(
    tokens: list[_Token], left: float, width: float, baseline: float, align: Align, final: bool
) -> list[PositionedRun]:
    unused = max(0.0, width - sum(token.width for token in tokens))
    if align is Align.RIGHT:
        left += unused
    elif align is Align.CENTER:
        left += unused / 2
    spaces = sum(token.text.isspace() for token in tokens[1:-1])
    stretch = unused / spaces if align is Align.JUSTIFY and spaces and not final else 0
    result: list[PositionedRun] = []
    join = False
    for index, token in enumerate(tokens):
        if join and result[-1].style == token.style:
            last = result[-1]
            result[-1] = PositionedRun(last.text + token.text, last.style, last.x, baseline)
        else:
            result.append(PositionedRun(token.text, token.style, left, baseline))
        extra = stretch if 0 < index < len(tokens) - 1 and token.text.isspace() else 0
        left += token.width + extra
        join = extra == 0
    return result


def layout_paragraphs(
    paragraphs: Sequence[Sequence[StyledText]],
    rect: Rect,
    align: Align = Align.LEFT,
    line_pitch: float | None = None,
    *,
    first_baseline: float | None = None,
) -> tuple[PositionedRun, ...]:
    """Wrap paragraphs into explicit baseline positions for PDF writing.

    Lines may continue below the requested box. The edit transaction checks page
    bounds and neighboring content before committing a layout.
    """
    x0, y0, x1, y1 = rect
    if not all(isfinite(value) for value in rect) or x0 >= x1 or y0 >= y1:
        raise ValueError("文字排版区域无效")
    fonts: dict[str, pymupdf.Font] = {}
    width = x1 - x0
    lines = [
        line
        for paragraph in paragraphs
        for line in _line_breaks(_tokens(paragraph, width, fonts), width)
    ]
    actual = [token for line, _ in lines for token in line]
    if not actual:
        return ()
    pitch = (
        line_pitch if line_pitch is not None else max(token.style.size for token in actual) * 1.25
    )
    baseline = first_baseline
    if baseline is None:
        baseline = y0 + max(
            token.style.size * _font(token.style, fonts).ascender for token in actual
        )
    if not isfinite(pitch) or pitch <= 0 or not isfinite(baseline):
        raise ValueError("文字行距或基线无效")
    return tuple(
        run
        for index, (tokens, final) in enumerate(lines)
        for run in _place_line(tokens, x0, width, baseline + index * pitch, align, final)
    )
