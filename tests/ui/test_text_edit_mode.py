"""Exercise hover and edit requests through the viewer's native mouse handlers."""

from __future__ import annotations

from pathlib import Path

import pymupdf
from PySide6.QtCore import QEvent, QPoint, QPointF, QSettings, Qt
from PySide6.QtGui import QAction, QMouseEvent
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from frpdf.core.document import PdfDocument
from frpdf.ui.main_window import MainWindow
from frpdf.ui.viewer.page_view import PageView


def _sample() -> PdfDocument:
    with pymupdf.open() as pdf:
        first = pdf.new_page(width=390, height=300)
        first.insert_text((45, 60), "First page")
        page = pdf.new_page(width=320, height=280)
        page.insert_text((45, 60), "First line", fontsize=14)
        page.insert_text((45, 78), "Second line", fontsize=14)
        page.draw_rect((20, 145, 130, 180), color=None, fill=(0.8, 0.4, 0.2))
        return PdfDocument.from_bytes(pdf.tobytes())


def _spot(view: PageView, page: int, x: float, y: float) -> QPoint:
    return view.mapFromScene(view.page_item(page).mapToScene(QPointF(x, y)))


def _move(view: PageView, position: QPoint) -> None:
    event = QMouseEvent(
        QEvent.Type.MouseMove,
        QPointF(position),
        QPointF(view.viewport().mapToGlobal(position)),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(view.viewport(), event)


def test_double_click_and_alt_double_click_in_reader_and_edit_mode(qtbot: QtBot) -> None:
    with _sample() as document:
        view = PageView()
        qtbot.addWidget(view)
        view.resize(470, 400)
        view.show()
        view.set_document(document)
        view.set_zoom(1.35)
        view.goto_page(1)
        spot = _spot(view, 1, 66, 76)
        with qtbot.waitSignal(view.text_edit_requested) as signal:
            qtbot.mouseDClick(view.viewport(), Qt.MouseButton.LeftButton, pos=spot)
        assert signal.args[0].page_no == 1
        assert signal.args[0].text == "First line\nSecond line"

        view.set_edit_mode(True)
        with qtbot.waitSignal(view.text_edit_requested) as signal:
            qtbot.mouseDClick(
                view.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.AltModifier, spot
            )
        assert signal.args[0].text == "Second line"


def test_edit_toolbar_hover_shows_text_and_graphic_outlines(qtbot: QtBot, tmp_path: Path) -> None:
    window = MainWindow(QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat))
    qtbot.addWidget(window)
    window.show()
    window.set_document(_sample())
    action = window.findChild(QAction, "editModeAction")
    assert action is not None and action.isCheckable()
    action.trigger()
    view = window.view
    assert view.edit_mode
    qtbot.waitUntil(lambda: view.viewport().isVisible())
    view.goto_page(1)
    _move(view, _spot(view, 1, 60, 58))
    assert view._edit_outline is not None
    assert view._edit_outline.parentItem() is view.page_item(1)
    assert view._edit_outline.pen().style() == Qt.PenStyle.DashLine
    _move(view, _spot(view, 1, 55, 155))
    assert view._edit_outline is not None and view._edit_outline.rect().width() == 110
    _move(view, _spot(view, 1, 200, 155))
    assert view._edit_outline is None
    action.trigger()
    assert not view.edit_mode
    window.set_document(None)
