"""Compatibility checks for the bundled PDF-to-Word converter."""

from io import BytesIO
from logging import INFO
from pathlib import Path
from sys import meta_path, modules
from types import ModuleType

import pymupdf
import pytest
from docx import Document

from frpdf.vendor.pdf2docx import Converter

CORPUS = Path(__file__).resolve().parent / "corpus" / "synthetic"


class _NoOpenCV:
    def find_spec(self, fullname: str, path: object, target: ModuleType | None = None) -> None:
        if fullname == "cv2":
            raise ModuleNotFoundError("No module named 'cv2'", name=fullname)


@pytest.fixture
def without_opencv(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delitem(modules, "cv2", raising=False)
    monkeypatch.setattr("sys.meta_path", [_NoOpenCV(), *meta_path])


def test_bundled_converter_retains_tables_without_opencv(
    without_opencv: None, caplog: pytest.LogCaptureFixture
) -> None:
    converter_logger = "frpdf.vendor.pdf2docx.converter"
    caplog.set_level(INFO, logger=converter_logger)
    converter = Converter(pdf_file=str(CORPUS / "table.pdf"))
    output = BytesIO()
    try:
        converter.convert(output, raw_exceptions=True)
    finally:
        converter.close()

    document = Document(output)
    assert len(document.tables) == 1
    assert len(document.tables[0].rows) == 3
    assert len(document.tables[0].columns) == 3
    progress = [record.getMessage() for record in caplog.records if record.name == converter_logger]
    assert any("[1/4]" in message for message in progress)
    assert any("[4/4]" in message for message in progress)


def test_bundled_converter_uses_office_font_for_pdf_helvetica() -> None:
    output = BytesIO()
    converter = Converter(pdf_file=str(CORPUS / "zh_en_mixed.pdf"))
    try:
        converter.convert(output, raw_exceptions=True)
    finally:
        converter.close()

    document = Document(output)
    fonts = {run.text.strip(): run.font.name for p in document.paragraphs for run in p.runs}
    assert fonts["Mixed Latin 2026"] == "Arial"
    assert fonts["中英混排"] == "Noto Sans SC"


@pytest.mark.parametrize("graphic", ["vector", "rotated_bitmap"])
def test_bundled_converter_explains_missing_graphics_dependency(
    without_opencv: None, graphic: str
) -> None:
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=300, height=200)
        page.insert_text((35, 30), "Graphics test", fontname="helv")
        if graphic == "rotated_bitmap":
            image = pymupdf.Pixmap(pymupdf.csRGB, (0, 0, 25, 15), False)
            image.clear_with(120)
            page.insert_image((80, 60, 155, 185), pixmap=image, rotate=90)
        else:
            page.draw_circle((125, 100), 30, fill=(1, 0, 0))
        pdf_bytes = pdf.tobytes()

    converter = Converter(stream=pdf_bytes)
    output = BytesIO()
    try:
        with pytest.raises(ImportError, match=r"OpenCV.*word-graphics"):
            converter.convert(output)
    finally:
        converter.close()

    assert output.getvalue() == b""
