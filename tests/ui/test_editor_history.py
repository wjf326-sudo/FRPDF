"""Qt actions use the core PDF journal and protect unsaved work."""

import pymupdf
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication, QMessageBox
from pytestqt.qtbot import QtBot

from frpdf.core.document import PdfDocument
from frpdf.ui.main_window import MainWindow


def test_history_shortcuts_refresh_raster_and_warn_on_close(qtbot: QtBot) -> None:
    with pymupdf.open() as fixture:
        fixture.new_page(width=300, height=500).insert_text((60, 70), "PAGE")
        document = PdfDocument.from_bytes(fixture.tobytes())

    def avoid_prompt_on_cleanup(widget: MainWindow) -> None:
        if widget.document is not None:
            widget.document.mark_saved()

    window = MainWindow()
    qtbot.addWidget(window, before_close_func=avoid_prompt_on_cleanup)
    window.show()
    window.set_document(document)
    window.activateWindow()
    window.view.setFocus()
    qtbot.waitUntil(lambda: window.isActiveWindow())
    undo = window.findChild(QAction, "undoAction")
    redo = window.findChild(QAction, "redoAction")
    assert undo is not None and redo is not None
    assert not undo.isEnabled() and not redo.isEnabled()

    with document.operation("旋转页面"):
        document._pdf[0].set_rotation(90)
    window.refresh_document_views()
    assert document.page_size(0) == (500, 300)
    assert window.windowTitle().endswith("*") and undo.isEnabled()

    qtbot.keyClick(window.view, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert document.page_size(0) == (300, 500)
    assert not window.windowTitle().endswith("*") and redo.isEnabled()

    qtbot.keyClick(window.view, Qt.Key.Key_Y, Qt.KeyboardModifier.ControlModifier)
    assert document.page_size(0) == (500, 300)
    assert window.windowTitle().endswith("*")

    def dismiss_cancel() -> None:
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, QMessageBox)
        dialog.reject()

    QTimer.singleShot(0, dismiss_cancel)
    assert not window.close()
    assert window.document is document and not document.is_closed

    document.mark_saved()
    assert window.close() and document.is_closed
