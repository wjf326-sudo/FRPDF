"""The bytes used to write PDF text also provide the actual Qt face."""

from pathlib import Path

import pytest
from fontTools.ttLib import TTCollection, TTFont
from PySide6.QtCore import QByteArray
from PySide6.QtGui import QFont, QFontDatabase, QRawFont
from PySide6.QtWidgets import QApplication

from frpdf.core.fonts import FontRequest, FontResolver
from frpdf.resources import resource_file


@pytest.mark.parametrize(("name", "bold"), [("宋体", False), ("黑体", True)])
def test_qt_registration_uses_same_face_as_pdf(qapp: QApplication, name: str, bold: bool) -> None:
    text = "中文字体 Mixed 2026"
    (run,) = FontResolver(system_fonts=()).resolve(text, FontRequest(name, bold))
    face = run.face
    qt_id = QFontDatabase.addApplicationFontFromData(QByteArray(face.data))
    assert qt_id >= 0
    try:
        font = QFont(face.qt_family)
        font.setPixelSize(64)
        font.setBold(face.bold)
        raw = QRawFont.fromFont(font)
        assert raw.isValid() and raw.familyName() == face.qt_family

        mupdf_font = face.mupdf_font()
        assert mupdf_font.name == face.qt_family
        gids = raw.glyphIndexesForString(text)
        assert all(gids) and list(gids) == [mupdf_font.has_glyph(ord(char)) for char in text]
        advances = raw.advancesForGlyphIndexes(gids, QRawFont.LayoutFlag.UseDesignMetrics)
        assert sum(point.x() for point in advances) == pytest.approx(
            mupdf_font.text_length(text, fontsize=64), rel=0.01
        )
    finally:
        QFontDatabase.removeApplicationFont(qt_id)


def test_qt_and_pdf_distinguish_faces_from_the_same_ttc(qapp: QApplication, tmp_path: Path) -> None:
    regular = resource_file("fonts/NotoSerifSC-Regular.otf")
    bold = resource_file("fonts/NotoSerifSC-Bold.otf")
    assert regular is not None and bold is not None
    collection_path = tmp_path / "same-family.ttc"
    with TTFont(regular) as first, TTFont(bold) as second:
        collection = TTCollection()
        collection.fonts = [first, second]
        collection.save(collection_path)

    resolver = FontResolver(system_fonts=(collection_path,))
    registered = []
    families = set()
    try:
        for heavy in (False, True):
            (run,) = resolver.resolve("同一字体集", FontRequest("Noto Serif SC", bold=heavy))
            face = run.face
            assert face.source == "system"
            qt_id = QFontDatabase.addApplicationFontFromData(QByteArray(face.data))
            assert qt_id >= 0
            registered.append(qt_id)
            assert face.mupdf_font().name == face.qt_family
            assert face.qt_family in QFontDatabase.applicationFontFamilies(qt_id)
            families.add(face.qt_family)
        assert len(families) == 2
    finally:
        for qt_id in registered:
            QFontDatabase.removeApplicationFont(qt_id)
