"""Verify application theme contrast and PDF rendering across theme changes."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pymupdf
import pytest
from PySide6.QtCore import QPointF, QRect, QSettings, Qt
from PySide6.QtGui import QAction, QColor, QImage, QPalette
from PySide6.QtWidgets import QApplication, QComboBox, QDialog, QLineEdit, QPushButton, QWidget
from pytestqt.qtbot import QtBot

from frpdf.core.document import PdfDocument
from frpdf.ui.main_window import MainWindow
from frpdf.ui.theme import apply_theme

ROLE = QPalette.ColorRole


@pytest.fixture
def system_theme(qapp: QApplication) -> Iterator[None]:
    apply_theme("system")
    yield
    apply_theme("system")


def _relative_luminance(color: QColor) -> float:
    channels = (color.redF(), color.greenF(), color.blueF())
    linear = [
        channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4
        for channel in channels
    ]
    return sum(
        value * weight for value, weight in zip(linear, (0.2126, 0.7152, 0.0722), strict=True)
    )


def _assert_readable(palette: QPalette) -> None:
    for foreground, background in (
        (ROLE.WindowText, ROLE.Window),
        (ROLE.Text, ROLE.Base),
        (ROLE.ButtonText, ROLE.Button),
        (ROLE.ToolTipText, ROLE.ToolTipBase),
        (ROLE.HighlightedText, ROLE.Highlight),
    ):
        lighter, darker = sorted(
            (
                _relative_luminance(palette.color(foreground)),
                _relative_luminance(palette.color(background)),
            ),
            reverse=True,
        )
        assert (lighter + 0.05) / (darker + 0.05) >= 4.5


def _wait_for_palette(qtbot: QtBot, widget: QWidget) -> None:
    qtbot.waitUntil(
        lambda: (
            widget.palette().color(ROLE.Highlight) == QApplication.palette().color(ROLE.Highlight)
        )
    )


def _switch_theme(qtbot: QtBot, widget: QWidget, theme: str) -> None:
    apply_theme(theme)
    _wait_for_palette(qtbot, widget)


@pytest.mark.parametrize("reset", ["system", "unknown-theme"])
def test_light_and_dark_update_open_widgets_and_restore_qt_defaults(
    qtbot: QtBot, qapp: QApplication, system_theme: None, reset: str
) -> None:
    line = QLineEdit("Application theme")
    qtbot.addWidget(line)
    line.show()
    baseline = QPalette(qapp.palette())
    style = qapp.style().objectName()
    scheme = qapp.styleHints().colorScheme()
    apply_theme("system")
    assert qapp.palette() == baseline

    _switch_theme(qtbot, line, "light")
    assert _relative_luminance(line.palette().color(ROLE.Base)) > 0.75
    _assert_readable(line.palette())
    _switch_theme(qtbot, line, "dark")
    assert _relative_luminance(line.palette().color(ROLE.Base)) < 0.1
    assert _relative_luminance(line.palette().color(ROLE.Text)) > 0.75
    _assert_readable(line.palette())
    _switch_theme(qtbot, line, reset)
    assert qapp.palette() == baseline
    assert qapp.style().objectName() == style
    assert qapp.styleHints().colorScheme() == scheme


def _view_area(window: MainWindow, x0: int, y0: int, x1: int, y1: int) -> QRect:
    page = window.view.page_item(0)
    top_left = window.view.mapFromScene(page.mapToScene(QPointF(x0, y0)))
    bottom_right = window.view.mapFromScene(page.mapToScene(QPointF(x1, y1)))
    return QRect(top_left, bottom_right).normalized()


def _capture_page_area(window: MainWindow, area: tuple[int, int, int, int]) -> QImage:
    rect = _view_area(window, *area)
    assert window.view.viewport().rect().contains(rect)
    return window.view.viewport().grab(rect).toImage().convertToFormat(QImage.Format.Format_RGB32)


def _choose_window_theme(qtbot: QtBot, window: MainWindow, theme: str) -> None:
    action = window.findChild(QAction, "preferencesAction")
    assert action is not None and action.isEnabled()
    action.trigger()
    dialog = window.findChild(QDialog, "preferencesDialog")
    assert dialog is not None
    qtbot.waitUntil(dialog.isVisible)
    choice = dialog.findChild(QComboBox, "interfaceTheme")
    confirm = dialog.findChild(QPushButton, "applyPreferences")
    assert choice is not None and choice.findData(theme) >= 0 and confirm is not None
    choice.setCurrentIndex(choice.findData(theme))
    qtbot.mouseClick(confirm, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: QApplication.activeModalWidget() is not dialog)
    _wait_for_palette(qtbot, window)


@pytest.mark.visual
def test_theme_keeps_pdf_and_active_text_preview_pixels(
    qtbot: QtBot, tmp_path: Path, system_theme: None
) -> None:
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=350, height=230)
        page.draw_rect((38, 63, 304, 113), fill=(0.9, 0.93, 0.75), color=None)
        page.draw_line((45, 96), (290, 98), color=(0.37, 0.46, 0.2), width=0.5)
        page.insert_text((60, 90), "FRPDF Theme verification 123", fontsize=14)
        document = PdfDocument.from_bytes(pdf.tobytes())

    window = MainWindow(QSettings(str(tmp_path / "theme.ini"), QSettings.Format.IniFormat))
    qtbot.addWidget(window, before_close_func=lambda item: item.set_document(None))
    window.resize(1000, 640)
    window.show()
    window.activateWindow()
    qtbot.waitUntil(window.isActiveWindow)
    window.set_document(document)
    window.view.goto_page(0)
    window.view.set_zoom(72 / window.view.logicalDpiX())
    qtbot.waitUntil(lambda: 0 in window.view._displayed)
    whole_page = (10, 10, 340, 220)
    _choose_window_theme(qtbot, window, "light")
    reference = _capture_page_area(window, whole_page)
    disk_render = document.render(0, 2)
    _choose_window_theme(qtbot, window, "dark")
    assert _capture_page_area(window, whole_page) == reference
    assert _relative_luminance(window.palette().color(ROLE.Window)) < 0.1

    window.activateWindow()
    qtbot.waitUntil(window.isActiveWindow)
    source = _view_area(window, 70, 85, 71, 86).topLeft()
    qtbot.mouseDClick(window.view.viewport(), Qt.MouseButton.LeftButton, pos=source)
    qtbot.waitUntil(lambda: window.text_editing.editor is not None)
    editor = window.text_editing.editor
    assert editor is not None
    # This area contains rendered glyphs and the underlying rule, away from the caret.
    detail = (112, 78, 224, 103)
    preview = _capture_page_area(window, detail)
    luminance = [
        _relative_luminance(preview.pixelColor(x, y))
        for x in range(preview.width())
        for y in range(preview.height())
    ]
    assert max(luminance) > 0.6 and min(luminance) < 0.2

    _choose_window_theme(qtbot, window, "light")
    assert window.text_editing.editor is editor
    assert _capture_page_area(window, detail) == preview
    assert document.render(0, 2) == disk_render
    assert not document.can_undo and not document.is_dirty
    assert window.close()
    assert window.text_editing.editor is None
