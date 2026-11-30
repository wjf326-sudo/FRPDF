"""Checks for the phase 0.7 pymupdf-lite smoke report."""

import pytest
from spikes.phase07_pdf_api import TABLE_CELLS, run_api_checks


def test_lite_pdf_apis_on_synthetic_corpus() -> None:
    report = run_api_checks()
    assert report["version"]["distribution"] == "pymupdf-lite"
    checks = report["checks"]
    assert checks["find_tables"] == {"rows": 3, "columns": 3, "cells": TABLE_CELLS}
    assert checks["render_text_and_fonts"]["embedded_font_sizes"]
    before, after = checks["images_and_forms"]["rewritten_widths"]
    assert before > after > 0
    assert checks["page_tools"]["undo"]
    assert all(checks["redaction_journal"].values())
    assert checks["password"]["wrong_password_rejected"] and checks["password"]["opened"]
    insert_pdf = report["limitations"]["insert_pdf_in_journal"]
    if not insert_pdf["native_compatible"]:
        assert "Can't undo/redo during an operation" in insert_pdf["error"]
        assert insert_pdf["fallback"] == "0.5 整文档快照"


def test_table_cells_roundtrip_through_xlsx() -> None:
    pytest.importorskip("openpyxl")
    result = run_api_checks()["checks"]["excel_roundtrip"]
    assert result["available"] and result["roundtrip"]
