"""Verify editable table cells and publication through the Excel tool."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from time import monotonic, sleep

import pymupdf
import pytest
from openpyxl import load_workbook

from frpdf.core.tools.to_excel import ExcelSpec, run
from frpdf.core.tools.worker import ToolTask


def _grid(page: pymupdf.Page) -> None:
    xs, ys = (40, 150, 260, 400), (45, 75, 105, 135, 165)
    for index, y in enumerate(ys):
        page.draw_line((xs[1] if index == 2 else xs[0], y), (xs[-1], y))
    for index, x in enumerate(xs):
        if index == 2:
            page.draw_line((x, ys[0]), (x, ys[2]))
            page.draw_line((x, ys[3]), (x, ys[-1]))
        else:
            page.draw_line((x, ys[0]), (x, ys[-1]))
    rows = (
        ("Group", "Amount", "Code"),
        ("Merged", "1,234.50", "=SUM(1,2)"),
        (None, "Merged across", None),
        ("0012", "12%", "12345678901234567"),
    )
    for index, row in enumerate(rows):
        for column, value in enumerate(row):
            if value is not None:
                page.insert_text((xs[column] + 8, ys[index] + 18), value)


@pytest.fixture
def source_pdf(tmp_path: Path) -> Path:
    source = tmp_path / "合并表格.pdf"
    with pymupdf.open() as pdf:
        _grid(pdf.new_page())
        rotated = pdf.new_page()
        _grid(rotated)
        rotated.set_rotation(90)
        pdf.new_page().insert_text((60, 80), "Plain text line")
        pdf.save(source)
    return source


def _cli(source: Path, output: Path, *options: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "frpdf",
            "cli",
            "to-excel",
            str(source),
            "-o",
            str(output),
            *options,
        ],
        env=dict(os.environ, PYTHONUTF8="1", PYMUPDF_SUGGEST_LAYOUT_ANALYZER="1"),
        capture_output=True,
        encoding="utf-8",
        check=False,
        timeout=30,
    )


def test_excel_cli_restores_merges_and_number_types(source_pdf: Path, tmp_path: Path) -> None:
    original = source_pdf.read_bytes()
    output = tmp_path / "表格.xlsx"
    result = _cli(source_pdf, output)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [str(output)]
    assert "第 3 页没有可导出" in result.stderr
    workbook = load_workbook(output)
    try:
        assert workbook.sheetnames == ["第1页_表1", "第2页_表1"]
        for sheet in workbook.worksheets:
            assert list(sheet.values) == [
                ("Group", "Amount", "Code"),
                ("Merged", 1234.5, "=SUM(1,2)"),
                (None, "Merged across", None),
                ("0012", 0.12, "12345678901234567"),
            ]
            assert {str(area) for area in sheet.merged_cells.ranges} == {"A2:A3", "B3:C3"}
            assert sheet["B2"].number_format == "#,##0.00"
            assert sheet["B4"].number_format == "0%"
            assert sheet["C2"].data_type == "s"
            assert sheet.column_dimensions["C"].width >= 17
    finally:
        workbook.close()
    assert source_pdf.read_bytes() == original


def test_excel_cli_combines_selected_tables_and_text_with_spacer(
    source_pdf: Path, tmp_path: Path
) -> None:
    output = tmp_path / "单表.xlsx"
    result = _cli(source_pdf, output, "--pages", "2-3", "--single-sheet", "--text-fallback")
    assert result.returncode == 0, result.stderr
    workbook = load_workbook(output)
    try:
        assert workbook.sheetnames == ["转换结果"]
        sheet = workbook.active
        assert {str(area) for area in sheet.merged_cells.ranges} == {"A2:A3", "B3:C3"}
        assert list(sheet.values)[-2:] == [(None, None, None), ("Plain text line", None, None)]
    finally:
        workbook.close()


def test_excel_cli_borderless_table_is_opt_in(tmp_path: Path) -> None:
    source = tmp_path / "borderless.pdf"
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        for index, row in enumerate((("Item", "Cost"), ("Pencil", "12"), ("Paper", "34"))):
            for x, value in zip((60, 160), row, strict=True):
                page.insert_text((x, 60 + index * 20), value)
        pdf.save(source)
    output = tmp_path / "borderless.xlsx"
    result = _cli(source, output)
    assert result.returncode == 1
    assert "没有可导出的表格" in result.stderr
    assert not output.exists()
    result = _cli(source, output, "--borderless")
    assert result.returncode == 0, result.stderr
    workbook = load_workbook(output)
    try:
        assert list(workbook.active.values) == [("Item", "Cost"), ("Pencil", 12), ("Paper", 34)]
    finally:
        workbook.close()


def test_excel_cli_respects_copy_permissions(source_pdf: Path, tmp_path: Path) -> None:
    restricted = tmp_path / "仅阅读.pdf"
    with pymupdf.open(source_pdf) as pdf:
        pdf.save(
            restricted,
            encryption=pymupdf.PDF_ENCRYPT_AES_256,
            owner_pw="test-owner-password",
            permissions=pymupdf.PDF_PERM_PRINT,
        )
    output = tmp_path / "禁止导出.xlsx"
    result = _cli(restricted, output)
    assert result.returncode == 1
    assert "权限禁止复制内容" in result.stderr
    assert not output.exists()
    assert not list(tmp_path.glob(".frpdf-*"))


def test_excel_worker_cancels_after_table_detection_begins(
    source_pdf: Path, tmp_path: Path
) -> None:
    many = tmp_path / "多页表格.pdf"
    with pymupdf.open(source_pdf) as source, pymupdf.open() as pdf:
        for _ in range(100):
            pdf.insert_pdf(source, from_page=0, to_page=0)
        pdf.save(many)
    target = tmp_path / "要保留.xlsx"
    target.write_bytes(b"previous workbook")
    spec = ExcelSpec(inputs=(many,), output=target, overwrite=True)
    requested = False
    with ToolTask(run, spec) as task:
        deadline = monotonic() + 30
        while not task.finished and monotonic() < deadline:
            updates = task.poll()
            if not requested and any("第 2 页" in update.message for update in updates):
                assert not task.finished
                task.cancel()
                requested = True
            sleep(0.01)
        assert requested and task.finished and task.cancelled
        assert task.error is None and task.result is None
    assert target.read_bytes() == b"previous workbook"
    assert not list(tmp_path.glob(".frpdf-*"))
