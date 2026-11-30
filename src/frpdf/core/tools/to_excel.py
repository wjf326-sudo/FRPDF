"""Extract PDF tables into editable, local Excel workbooks."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING
from unicodedata import east_asian_width

import pymupdf

from frpdf.core.page_ranges import parse_page_ranges
from frpdf.core.tools.models import (
    Progress,
    Spec,
    ToolCancelled,
    ToolError,
    ToolResult,
    check_cancelled,
)
from frpdf.core.tools.pdf import ensure_text_copy_allowed, open_tool_pdf, unique_pdf_stem

if TYPE_CHECKING:
    from openpyxl import Workbook
    from openpyxl.worksheet.worksheet import Worksheet
    from pymupdf.table import Table

_NUMBER = re.compile(
    r"(?P<whole>[+-]?(?:[1-9][0-9]{0,2}(?:,[0-9]{3})+|0|[1-9][0-9]*))"
    r"(?:\.(?P<fraction>[0-9]+))?(?P<percent>%)?"
)
_MAX_ROWS = 1_048_576
_MAX_COLUMNS = 16_384
_MAX_CELL_TEXT = 32_767


@dataclass(frozen=True, slots=True, kw_only=True)
class ExcelSpec(Spec):
    """Choose per-file pages, table detection, and worksheet layout."""

    page_ranges: tuple[str | None, ...] = ()
    passwords: tuple[str | None, ...] = field(default=(), repr=False)
    borderless: bool = False
    single_sheet: bool = False
    text_fallback: bool = False


@dataclass(frozen=True, slots=True)
class _Cell:
    row: int
    column: int
    last_row: int
    last_column: int
    text: str


@dataclass(frozen=True, slots=True)
class _Block:
    name: str
    rows: int
    cells: tuple[_Cell, ...]
    infer_numbers: bool = True


def _table_block(table: Table, name: str, *, borderless: bool = False) -> _Block | None:
    boxes = table.cells
    x_edges = sorted({x for x0, _, x1, _ in boxes for x in (x0, x1)})
    y_edges = sorted({y for _, y0, _, y1 in boxes for y in (y0, y1)})
    xs = {value: index for index, value in enumerate(x_edges, 1)}
    ys = {value: index for index, value in enumerate(y_edges, 1)}
    cells: list[_Cell] = []
    for row, texts in zip(table.rows, table.extract(), strict=True):
        for box, text in zip(row.cells, texts, strict=True):
            if box is None:
                continue
            x0, y0, x1, y1 = box
            cells.append(_Cell(ys[y0], xs[x0], ys[y1] - 1, xs[x1] - 1, text or ""))

    if not borderless:
        return _Block(name, len(ys) - 1, tuple(cells))

    # Text inference generates empty spacer rows between visible baselines.
    # Keep only inferred grids with content in more than one row and column.
    content = [cell for cell in cells if cell.text.strip()]
    kept_rows = {row: index for index, row in enumerate(sorted({cell.row for cell in content}), 1)}
    if len(kept_rows) < 2 or len({cell.column for cell in content}) < 2:
        return None
    compact = tuple(
        _Cell(kept_rows[cell.row], cell.column, kept_rows[cell.row], cell.column, cell.text)
        for cell in content
    )
    return _Block(name, len(kept_rows), compact)


def _page_blocks(page: pymupdf.Page, spec: ExcelSpec) -> list[_Block]:
    number = page.number + 1
    if not page.rotation:
        return _extract_blocks(page, number, spec)
    # Table detection can temporarily rewrite a rotated page. The copy
    # exposes the table in its original logical (unrotated) order.
    with pymupdf.open() as copy:
        copy.insert_pdf(
            page.parent,
            from_page=page.number,
            to_page=page.number,
            rotate=0,
            links=False,
            annots=False,
            widgets=False,
        )
        return _extract_blocks(copy[0], number, spec)


def _extract_blocks(page: pymupdf.Page, number: int, spec: ExcelSpec) -> list[_Block]:
    tables = page.find_tables(strategy="lines_strict", use_layout=False).tables
    inferred = not tables and spec.borderless
    if inferred:
        tables = page.find_tables(strategy="text", use_layout=False).tables
    blocks: list[_Block] = []
    for index, table in enumerate(sorted(tables, key=lambda item: (item.bbox[1], item.bbox[0])), 1):
        block = _table_block(table, f"第{number}页_表{index}", borderless=inferred)
        if block is not None:
            blocks.append(block)
    if not blocks and spec.text_fallback:
        lines = [line for line in page.get_text(sort=True).splitlines() if line.strip()]
        if lines:
            cells = tuple(_Cell(row, 1, row, 1, line) for row, line in enumerate(lines, 1))
            blocks.append(_Block(f"第{number}页_文本", len(lines), cells, infer_numbers=False))
    return blocks


def _number_value(text: str) -> tuple[Decimal, str] | None:
    match = _NUMBER.fullmatch(text.strip())
    if match is None:
        return None
    whole, fraction, percent = match.groups()
    fraction = fraction or ""
    digits = whole.replace(",", "")
    # Excel rounds numbers to 15 significant digits. Keep longer values literal.
    if len(digits.lstrip("+-") + fraction) > 15:
        return None
    value = Decimal(f"{digits}.{fraction}")
    style = "#,##0" if "," in whole else "0"
    if fraction:
        style += "." + len(fraction) * "0"
    if percent:
        value /= 100
        style += "%"
    return value, style


def _append_block(
    sheet: Worksheet, block: _Block, offset: int, widths: dict[int, int], progress: Progress
) -> None:
    from openpyxl.styles import Alignment

    if offset + block.rows > _MAX_ROWS:
        raise ToolError("工作表超过 Excel 的最大行数，请缩小页码范围或使用独立工作表")
    wrapped = Alignment(vertical="top", wrap_text=True)
    merges: list[_Cell] = []
    for index, item in enumerate(block.cells):
        if index % 128 == 0:
            check_cancelled(progress)
        if item.last_column > _MAX_COLUMNS or len(item.text) > _MAX_CELL_TEXT:
            raise ToolError("识别结果超过 Excel 的列数或单元格字符数上限")
        if not (item.row <= item.last_row and item.column <= item.last_column):
            raise ToolError("识别到尺寸无效的单元格")
        cell = sheet.cell(row=offset + item.row, column=item.column)
        if item.text:
            numeric = _number_value(item.text) if block.infer_numbers else None
            if numeric is None:
                cell.value = item.text
                cell.data_type = "s"
            else:
                cell.value, cell.number_format = numeric
            cell.alignment = wrapped
            width = max(
                sum(2 if east_asian_width(char) in ("F", "W") else 1 for char in line)
                for line in item.text.split("\n")
            )
            columns = item.last_column - item.column + 1
            for column in range(item.column, item.last_column + 1):
                widths[column] = max(widths.get(column, 0), (width + columns - 1) // columns)
        if item.row != item.last_row or item.column != item.last_column:
            merges.append(item)
    for item in merges:
        check_cancelled(progress)
        if any(
            other is not item
            and item.row <= other.last_row
            and item.last_row >= other.row
            and item.column <= other.last_column
            and item.last_column >= other.column
            for other in block.cells
        ):
            raise ToolError("识别到相互重叠的单元格，无法安全还原合并区域")
        sheet.merge_cells(
            start_row=offset + item.row,
            end_row=offset + item.last_row,
            start_column=item.column,
            end_column=item.last_column,
        )


def _write_workbook(
    workbook: Workbook, output: Path, widths: dict[str, dict[int, int]], progress: Progress
) -> None:
    from openpyxl import load_workbook
    from openpyxl.utils import get_column_letter

    for sheet in workbook.worksheets:
        for column, width in widths[sheet.title].items():
            sheet.column_dimensions[get_column_letter(column)].width = min(max(width + 3, 10), 65)
    check_cancelled(progress)
    workbook.save(output)
    check_cancelled(progress)
    reopened = load_workbook(output, read_only=True)
    try:
        if reopened.sheetnames != workbook.sheetnames:
            raise ToolError("无法核对生成的工作表")
    finally:
        reopened.close()


def _convert_one(
    source: Path,
    output: Path,
    selection: str | None,
    password: str | None,
    spec: ExcelSpec,
    progress: Progress,
    file_index: int,
) -> list[str]:
    from openpyxl import Workbook

    workbook = Workbook()
    workbook.remove(workbook.active)
    widths: dict[str, dict[int, int]] = {}
    messages: list[str] = []
    offset = 0
    begin, total = 100 * file_index, 100 * len(spec.inputs)
    try:
        with open_tool_pdf(source, password) as document:
            ensure_text_copy_allowed(document)
            pages = (
                parse_page_ranges(selection, document.page_count)
                if selection is not None
                else range(document.page_count)
            )
            for index, page in enumerate(pages):
                check_cancelled(progress)
                progress.update(
                    begin + 95 * index // len(pages),
                    total,
                    f"正在识别 {source.name} 第 {page + 1} 页的表格",
                )
                blocks = _page_blocks(document._pdf[page], spec)
                if not blocks:
                    messages.append(f"{source.name} 第 {page + 1} 页没有可导出的表格或文字")
                for block in blocks:
                    name = "转换结果" if spec.single_sheet else block.name
                    sheet = workbook[name] if name in widths else workbook.create_sheet(name)
                    _append_block(sheet, block, offset, widths.setdefault(name, {}), progress)
                    if spec.single_sheet:
                        offset += block.rows + 1
        if not workbook.worksheets:
            hint = "扫描件需要 OCR" if spec.text_fallback else "可尝试按文本行导出"
            raise ToolError(f"所选页没有可导出的表格；{hint}")
        progress.update(begin + 95, total, f"正在写入 {output.name}")
        _write_workbook(workbook, output, widths, progress)
    finally:
        workbook.close()
    return messages


def run(spec: ExcelSpec, progress: Progress) -> ToolResult:
    """Convert selected PDF pages to staged XLSX files without modifying their sources."""
    count = len(spec.inputs)
    if not count:
        raise ToolError("请选择源 PDF")
    ranges = spec.page_ranges or (None,) * count
    passwords = spec.passwords or (None,) * count
    if len(ranges) != count or len(passwords) != count:
        raise ToolError("页码范围和密码必须与输入文件一一对应")
    if count == 1 and spec.output.suffix.casefold() != ".xlsx":
        raise ToolError("Excel 输出文件的扩展名必须为 .xlsx")
    if count > 1 and spec.overwrite:
        raise ToolError("批量转换需要新的输出文件夹")

    check_cancelled(progress)
    if count > 1:
        spec.output.mkdir()
    outputs: list[Path] = []
    messages: list[str] = []
    stems: set[str] = set()
    for index, (source, selection, password) in enumerate(
        zip(spec.inputs, ranges, passwords, strict=True)
    ):
        check_cancelled(progress)
        output = (
            spec.output if count == 1 else spec.output / f"{unique_pdf_stem(source, stems)}.xlsx"
        )
        try:
            messages.extend(
                _convert_one(source, output, selection, password, spec, progress, index)
            )
        except ToolCancelled:
            raise
        except (OSError, ValueError, RuntimeError) as error:
            raise ToolError(f"{source.name}：{error}") from error
        outputs.append(output)
    check_cancelled(progress)
    progress.update(100 * count, 100 * count, "Excel 转换完成")
    return ToolResult(tuple(outputs), tuple(messages))
