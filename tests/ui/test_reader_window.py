"""Witness the main-window reader controls using a live Qt event loop."""

import pymupdf
from PySide6.QtWidgets import QSpinBox, QToolBar
from pytestqt.qtbot import QtBot

from frpdf.core.document import PdfDocument
from frpdf.ui.main_window import MainWindow


def test_window_reader_goes_to_page_and_owns_document(qtbot: QtBot) -> None:
    with pymupdf.open() as fixture:
        for index in range(5):
            fixture.new_page().insert_text((72, 72), f"Page {index + 1}")
        document = PdfDocument.from_bytes(fixture.tobytes())

    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    toolbar = window.findChild(QToolBar, "readerToolbar")
    pages = window.findChild(QSpinBox, "readerPageNumber")
    zoom = window.findChild(QSpinBox, "readerZoom")
    assert toolbar is not None and pages is not None and zoom is not None
    assert not toolbar.isEnabled()

    window.set_document(document)
    assert toolbar.isEnabled()
    assert pages.value() == 1 and pages.maximum() == 5
    pages.setValue(4)
    qtbot.waitUntil(lambda: window.view.page_index == 3)
    zoom.setValue(200)
    qtbot.waitUntil(lambda: window.view.zoom == 2)

    window.close()
    assert document.is_closed
    assert window.document is None
