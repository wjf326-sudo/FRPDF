"""Exercise saving and exporting through the window actions."""

from pathlib import Path

import pymupdf
import pytest
from PySide6.QtCore import QSettings
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QCheckBox, QDialog, QFileDialog, QMessageBox
from pytestqt.qtbot import QtBot

from frpdf.ui.export_options import ExportOptionsDialog
from frpdf.ui.main_window import MainWindow


def test_save_and_export_keep_document_history(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "正式样本.pdf"
    with pymupdf.open() as pdf:
        pdf.new_page(width=240, height=360).insert_text((40, 55), "WORKING DOCUMENT")
        pdf.set_metadata({"author": "Synthetic author", "title": "Sample"})
        pdf.save(path)

    def clean_up(widget: MainWindow) -> None:
        if widget.document is not None:
            widget.document.mark_saved()

    def unexpected_warning(parent: object, title: str, message: str) -> None:
        pytest.fail(f"{title} — {message}")

    monkeypatch.setattr(QMessageBox, "warning", unexpected_warning)
    window = MainWindow(QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat))
    qtbot.addWidget(window, before_close_func=clean_up)
    assert window.open_path(path)
    original = window.document
    assert original is not None

    rotate = window.findChild(QAction, "rotatePagesRightAction")
    save = window.findChild(QAction, "saveAction")
    undo = window.findChild(QAction, "undoAction")
    redo = window.findChild(QAction, "redoAction")
    export = window.findChild(QAction, "exportPdfAction")
    assert rotate and save and undo and redo and export
    rotate.trigger()
    assert original.is_dirty
    save.trigger()
    assert not original.is_dirty and original.can_undo
    with pymupdf.open(path) as stored:
        assert stored[0].rotation == 90
        assert stored.metadata["author"] == "Synthetic author"

    undo.trigger()
    assert original.is_dirty and original.page_size(0) == (240, 360)
    redo.trigger()
    assert not original.is_dirty and original.page_size(0) == (360, 240)

    target = tmp_path / "导出清除元数据.pdf"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(target), ""))

    def accept_export(dialog: ExportOptionsDialog) -> int:
        checkbox = dialog.findChild(QCheckBox, "exportClearMetadata")
        assert checkbox is not None
        checkbox.setChecked(True)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(ExportOptionsDialog, "exec", accept_export)
    export.trigger()
    with pymupdf.open(target) as output:
        assert not output.metadata["author"]
        assert output[0].rotation == 90
    assert original.path == path and not original.is_dirty and original.can_undo
