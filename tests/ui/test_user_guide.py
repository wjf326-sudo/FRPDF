"""Verify the offline guide from the main window and from bundle assets."""

import sys
from pathlib import Path

import pytest
from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QTextBrowser
from pytestqt.qtbot import QtBot

from frpdf.ui.main_window import MainWindow
from frpdf.ui.user_guide import UserGuideDialog


def test_help_menu_opens_offline_guide_without_a_pdf(qtbot: QtBot, tmp_path: Path) -> None:
    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    window = MainWindow(settings)
    qtbot.addWidget(window)
    window.show()
    action = window.findChild(QAction, "userGuideAction")
    assert action is not None and action.isEnabled()
    action.trigger()
    dialog = window.findChild(UserGuideDialog, "userGuideDialog")
    assert dialog is not None and dialog.isVisible()
    browser = dialog.findChild(QTextBrowser, "userGuideText")
    assert browser is not None and browser.isReadOnly() and not browser.openLinks()
    for term in ("另存为", "Excel", "OCR"):
        assert term in browser.toPlainText()
    assert window.document is None
    qtbot.keyClick(dialog, Qt.Key.Key_Escape)
    qtbot.waitUntil(lambda: window.findChild(UserGuideDialog) is None)


def test_guide_reads_bundle_asset(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset = tmp_path / "assets/docs/user-guide.md"
    asset.parent.mkdir(parents=True)
    asset.write_text("# 打包指南\n\n这是包内的文字。", encoding="utf-8")
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    dialog = UserGuideDialog()
    qtbot.addWidget(dialog)
    browser = dialog.findChild(QTextBrowser, "userGuideText")
    assert browser is not None and browser.toPlainText() == "打包指南\n这是包内的文字。"
