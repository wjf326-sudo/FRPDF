"""Exercise the PDF APIs relied on by phase 0.7 with synthetic documents."""

from __future__ import annotations

import hashlib
from importlib.metadata import version
from io import BytesIO
from pathlib import Path
from typing import Any

import pymupdf
from PIL import Image

CORPUS = Path(__file__).resolve().parents[1] / "tests" / "corpus" / "synthetic"
TABLE_CELLS = [["品名", "数量", "单价"], ["钢笔", "2", "12.50"], ["纸张", "10", "3.00"]]


def run_api_checks() -> dict[str, Any]:
    """Run and report behavior checks against the installed pymupdf-lite."""
    table = _check_tables()
    return {
        "version": {
            "distribution": "pymupdf-lite",
            "distribution_version": version("pymupdf-lite"),
            "pymupdf": pymupdf.VersionBind,
            "mupdf": pymupdf.VersionFitz,
        },
        "checks": {
            "find_tables": table,
            "excel_roundtrip": _check_excel(table["cells"]),
            "render_text_and_fonts": _check_text(),
            "images_and_forms": _check_images(),
            "page_tools": _check_pages(),
            "redaction_journal": _check_redaction(),
            "password": _check_password(),
        },
        "limitations": {"insert_pdf_in_journal": _check_journal_insert()},
    }


def _check_tables() -> dict[str, Any]:
    with _open_sample("table.pdf") as document:
        tables = document[0].find_tables(strategy="lines").tables
        _require(len(tables) == 1, "find_tables() 未找到唯一的带边框表格")
        table = tables[0]
        cells = table.extract()
        _require(cells == TABLE_CELLS, f"find_tables() 单元格不一致：{cells!r}")
        return {"rows": table.row_count, "columns": table.col_count, "cells": cells}


def _check_excel(cells: list[list[str]]) -> dict[str, Any]:
    try:
        from openpyxl import Workbook, load_workbook
    except ModuleNotFoundError as exc:
        if exc.name != "openpyxl":
            raise
        return {"available": False, "reason": "未安装可选的 openpyxl"}

    with BytesIO() as output:
        workbook = Workbook()
        for row in cells:
            workbook.active.append(row)
        workbook.save(output)
        workbook.close()
        output.seek(0)
        reopened = load_workbook(output, read_only=True)
        try:
            restored = [list(row) for row in reopened.active.values]
        finally:
            reopened.close()
    _require(restored == cells, f"XLSX 重开后表格单元格不一致：{restored!r}")
    return {"available": True, "roundtrip": True, "version": version("openpyxl")}


def _check_text() -> dict[str, Any]:
    with _open_sample("zh_sans.pdf") as document:
        page = document[0]
        text = page.get_text()
        display = page.get_displaylist(annots=False)
        pixmap = display.get_pixmap()
        raster = _digest(pixmap.samples_mv)
        font_sizes = [len(document.extract_font(entry[0])[3]) for entry in page.get_fonts()]
        _require("粗体黑体" in text and page.get_texttrace(), "文字提取未得到预期字形")
        _require(bool(font_sizes) and all(font_sizes), "extract_font() 未返回内嵌字节")
        document.subset_fonts(fallback=True)
        data = document.tobytes(garbage=3, deflate=True, use_objstms=1, incremental=False)
    with pymupdf.open(stream=data, filetype="pdf") as copy:
        _require(not copy.is_repaired and copy[0].get_text() == text, "字体子集化后重开文字不同")
        _require(_raster(copy[0]) == raster, "字体子集化后重开像素不同")
    return {"render_size": [pixmap.width, pixmap.height], "embedded_font_sizes": font_sizes}


def _check_images() -> dict[str, Any]:
    with _open_sample("text_over_image.pdf") as source, pymupdf.open() as document:
        page = source[0]
        placed = page.get_image_info(xrefs=True)[0]
        extracted = source.extract_image(placed["xref"])
        page = document.new_page(width=400, height=400)
        form = page.show_pdf_page(pymupdf.Rect(0, 0, 300, 300), source, 0)
        _require(form in [item[0] for item in page.get_xobjects()], "show_pdf_page() 未生成 Form")
        _require(
            "叠在图片上" in page.get_text()
            and page.get_image_info(xrefs=True)[0]["digest"] == placed["digest"],
            "Form 中的文字或图片发生变化",
        )
        _require(bool(extracted["image"]), "extract_image() 未返回图片内容")
    with pymupdf.open() as document:
        page = document.new_page(width=144, height=144)
        source_image = Image.linear_gradient("L").resize((256, 256)).convert("RGB")
        with BytesIO() as image:
            source_image.save(image, format="JPEG", quality=90)
            page.insert_image(pymupdf.Rect(36, 36, 72, 72), stream=image.getvalue())
        width_before = page.get_image_info()[0]["width"]
        document.rewrite_images(dpi_threshold=110, dpi_target=72, quality=70)
        compressed = document.tobytes(deflate=True, incremental=False)
    with pymupdf.open(stream=compressed, filetype="pdf") as result:
        width_after = result[0].get_image_info()[0]["width"]
        _require(0 < width_after < width_before, "rewrite_images() 未降低图片分辨率")
    return {
        "extracted_type": extracted["ext"],
        "image_size": [extracted["width"], extracted["height"]],
        "rewritten_widths": [width_before, width_after],
    }


def _check_pages() -> dict[str, Any]:
    with _open_sample("shared_image.pdf") as source, pymupdf.open() as working:
        working.insert_pdf(source)
        first = source[0].get_text()
        second = source[1].get_text()
        _require([page.get_text() for page in working] == [first, second], "insert_pdf() 页序不同")
        working.journal_enable()
        working.journal_start_op("归整合成页")
        try:
            working.move_page(1, 0)
            working.delete_page(1)
            working[0].set_rotation(90)
        finally:
            working.journal_stop_op()
        _require(
            len(working) == 1 and _display_text(working[0]) == second and working[0].rotation == 90,
            "移动、删除或旋转页面的结果不符",
        )
        working.journal_undo()
        _require(
            [page.get_text() for page in working] == [first, second]
            and all(page.rotation == 0 for page in working),
            "页面操作撤销未恢复页序或旋转",
        )
    return {"inserted_pages": 2, "pages_after_edit": 1, "rotation": 90, "undo": True}


def _check_redaction() -> dict[str, Any]:
    with _open_sample("text_over_image.pdf") as document:
        page = document[0]
        target = page.search_for("叠在图片上")[0]
        image = page.get_image_info(xrefs=True)[0]["digest"]
        before = _raster(page)
        document.journal_enable()
        document.journal_start_op("删除合成文字")
        try:
            page.add_redact_annot(target, fill=False, cross_out=False)
            _require(
                page.apply_redactions(
                    images=pymupdf.PDF_REDACT_IMAGE_NONE,
                    graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
                    text=pymupdf.PDF_REDACT_TEXT_REMOVE,
                ),
                "apply_redactions() 没有处理目标",
            )
        finally:
            document.journal_stop_op()
        after = _raster(document[0])
        _require(
            not document[0].get_text().strip()
            and image == document[0].get_image_info(xrefs=True)[0]["digest"]
            and before != after,
            "未只删除目标文字",
        )
        document.journal_undo()
        _require(_raster(document[0]) == before, "涂销撤销像素与原始不同")
        document.journal_redo()
        _require(_raster(document[0]) == after, "涂销重做像素与首次操作不同")
    return {"preserved_image": True, "removed_text": True, "undo": True, "redo": True}


def _check_password() -> dict[str, Any]:
    with pymupdf.open() as document:
        document.new_page().insert_text((36, 60), "Password smoke")
        payload = document.tobytes(
            encryption=pymupdf.PDF_ENCRYPT_AES_256,
            owner_pw="phase07-owner",
            user_pw="phase07-user",
        )
    with pymupdf.open(stream=payload, filetype="pdf") as locked:
        _require(locked.needs_pass and not locked.authenticate("wrong"), "错误密码未被拒绝")
        _require(
            bool(locked.authenticate("phase07-user")) and "Password smoke" in locked[0].get_text(),
            "正确密码未能恢复合成 PDF 文字",
        )
    return {"encryption": "AES-256", "wrong_password_rejected": True, "opened": True}


def _check_journal_insert() -> dict[str, Any]:
    with _open_sample("shared_image.pdf") as source, pymupdf.open() as working:
        working.new_page()
        working.journal_enable()
        working.journal_start_op("原生插页兼容性")
        try:
            working.insert_pdf(source, from_page=0, to_page=0)
        except RuntimeError as exc:
            if "Can't undo/redo during an operation" not in str(exc):
                raise
            _require(len(working) == 1, "插页拒绝后文档页数发生变化")
            return {"native_compatible": False, "error": str(exc), "fallback": "0.5 整文档快照"}
        finally:
            working.journal_stop_op()
        _require(len(working) == 2, "journal 中原生插页未添加预期页面")
        working.journal_undo()
        _require(len(working) == 1, "原生插页撤销未还原文档")
        return {"native_compatible": True}


def _open_sample(name: str) -> pymupdf.Document:
    return pymupdf.open(stream=(CORPUS / name).read_bytes(), filetype="pdf")


def _raster(page: pymupdf.Page) -> str:
    pixmap = page.get_pixmap(annots=False)
    return _digest(pixmap.samples_mv)


def _display_text(page: pymupdf.Page) -> str:
    # The rotated Page.get_text() path may touch the page dictionary, unlike a display list.
    display = page.get_displaylist(annots=False)
    return pymupdf.TextPage(display.get_textpage()).extractText()


def _digest(data: memoryview) -> str:
    return hashlib.sha256(data).hexdigest()


def _require(condition: bool, detail: str) -> None:
    if not condition:
        raise RuntimeError(detail)
