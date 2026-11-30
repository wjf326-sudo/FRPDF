"""Verify interactive search and the page-view overlay lifecycle."""

from pathlib import Path

import pymupdf
import pytest
from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QGraphicsPathItem, QLabel, QLineEdit
from pytestqt.qtbot import QtBot

from frpdf.core.document import PdfDocument, Rect
from frpdf.ui.main_window import MainWindow
from frpdf.ui.viewer import find_toolbar
from frpdf.ui.viewer.find_toolbar import FindToolbar


def _make_document(page_count: int, hits: dict[int, float]) -> PdfDocument:
    with pymupdf.open() as pdf:
        for index in range(page_count):
            page = pdf.new_page(width=400, height=1600)
            if index in hits:
                page.insert_text((32, hits[index]), "needle", fontname="helv", fontsize=20)
        return PdfDocument.from_bytes(pdf.tobytes())


def _open_reader(qtbot: QtBot, tmp_path: Path, document: PdfDocument) -> MainWindow:
    settings = QSettings(str(tmp_path / "find.ini"), QSettings.Format.IniFormat)
    window = MainWindow(settings)
    qtbot.addWidget(window)
    window.resize(900, 540)
    window.show()
    window.set_document(document)
    window.view.setFocus()
    window.activateWindow()
    qtbot.waitUntil(window.view.hasFocus)
    return window


def _overlays(window: MainWindow) -> list[QGraphicsPathItem]:
    return [item for item in window.view.scene().items() if isinstance(item, QGraphicsPathItem)]


def test_find_shortcuts_scroll_to_text_and_wrap(qtbot: QtBot, tmp_path: Path) -> None:
    window = _open_reader(qtbot, tmp_path, _make_document(3, {0: 1330, 2: 1000}))
    toolbar = window.findChild(FindToolbar, "findToolbar")
    field = window.findChild(QLineEdit, "findInput")
    status = window.findChild(QLabel, "findStatus")
    previous = window.findChild(QAction, "findPreviousAction")
    assert toolbar is not None and field is not None and status is not None and previous is not None
    assert not toolbar.isVisible()

    qtbot.keyClick(window.view, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
    qtbot.waitUntil(lambda: toolbar.isVisible() and field.hasFocus())
    field.setText("needle")
    qtbot.waitUntil(lambda: status.text() == "1 / 2" and len(_overlays(window)) == 1)
    assert window.view.page_index == 0
    first = _overlays(window)[0].sceneBoundingRect()
    assert first.center().y() > 1300
    assert window.view.viewport().rect().contains(window.view.mapFromScene(first.center()))

    qtbot.keyClick(field, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: status.text() == "2 / 2" and window.view.page_index == 2)
    qtbot.keyClick(field, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
    qtbot.waitUntil(lambda: status.text() == "1 / 2" and window.view.page_index == 0)
    previous.trigger()
    assert status.text() == "2 / 2" and window.view.page_index == 2

    qtbot.keyClick(field, Qt.Key.Key_Escape)
    qtbot.waitUntil(lambda: not toolbar.isVisible() and not _overlays(window))
    assert not field.text()


def test_find_batches_and_cancels_pending_work_on_document_switch(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    document = _make_document(100, {0: 250, 98: 250})
    window = _open_reader(qtbot, tmp_path, document)
    toolbar = window.findChild(FindToolbar, "findToolbar")
    field = window.findChild(QLineEdit, "findInput")
    assert toolbar is not None and field is not None
    calls: list[int] = []
    search = PdfDocument.search_page

    def count_pages(pdf: PdfDocument, index: int, word: str) -> list[Rect]:
        calls.append(index)
        return search(pdf, index, word)

    monkeypatch.setattr(PdfDocument, "search_page", count_pages)
    toolbar.open_find()
    field.setText("needle")
    toolbar._scan_batch()
    assert calls == [0]
    before_switch = calls.copy()

    window.set_document(_make_document(1, {}))
    qtbot.wait(170)
    assert document.is_closed
    assert not toolbar.isVisible() and not _overlays(window)
    assert not field.text()
    assert calls == before_switch


def test_find_bounds_scan_work_by_time_and_page_count(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = _open_reader(qtbot, tmp_path, _make_document(100, {}))
    toolbar = window.findChild(FindToolbar, "findToolbar")
    field = window.findChild(QLineEdit, "findInput")
    assert toolbar is not None and field is not None
    elapsed = 0.0
    page_time = 0.005
    calls: list[int] = []

    def count_pages(_pdf: PdfDocument, index: int, _word: str) -> list[Rect]:
        nonlocal elapsed
        calls.append(index)
        elapsed += page_time
        return []

    monkeypatch.setattr(find_toolbar, "monotonic", lambda: elapsed)
    monkeypatch.setattr(PdfDocument, "search_page", count_pages)
    toolbar.open_find()
    field.setText("needle")
    toolbar._scan_batch()
    assert calls == [0, 1, 2]

    page_time = 0.0
    toolbar._scan_batch()
    assert calls == list(range(35))
    assert not _overlays(window)
    toolbar.close_find()


def test_find_restarts_and_closes_between_batches(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = _open_reader(qtbot, tmp_path, _make_document(100, {10: 250, 60: 250, 90: 250}))
    toolbar = window.findChild(FindToolbar, "findToolbar")
    field = window.findChild(QLineEdit, "findInput")
    status = window.findChild(QLabel, "findStatus")
    assert toolbar is not None and field is not None and status is not None
    window.view.goto_page(60)
    calls: list[tuple[int, str]] = []
    search = PdfDocument.search_page

    def count_pages(pdf: PdfDocument, index: int, word: str) -> list[Rect]:
        calls.append((index, word))
        return search(pdf, index, word)

    monkeypatch.setattr(PdfDocument, "search_page", count_pages)
    toolbar.open_find()
    field.setText("nee")
    toolbar._scan_batch()
    assert calls == [(60, "nee")]
    qtbot.waitUntil(lambda: toolbar._scanning() and len(_overlays(window)) == 1)
    before_replacement = calls.copy()

    field.setText("needle")
    assert not _overlays(window)
    qtbot.waitUntil(lambda: status.text() == "1 / 3" and len(_overlays(window)) == 1)
    assert calls == before_replacement + [(page % 100, "needle") for page in range(60, 160)]
    for page in (90, 10, 60):
        qtbot.keyClick(field, Qt.Key.Key_Return)
        qtbot.waitUntil(
            lambda page=page: window.view.page_index == page and len(_overlays(window)) == 1
        )

    field.setText("ne")
    toolbar._scan_batch()
    assert toolbar._scanning()
    before_close = calls.copy()
    qtbot.keyClick(field, Qt.Key.Key_Escape)
    qtbot.waitUntil(lambda: not toolbar.isVisible() and window.view.hasFocus())
    qtbot.wait(170)
    assert not _overlays(window)
    assert calls == before_close
