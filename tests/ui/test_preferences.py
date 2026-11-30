"""Use application actions to verify saved preferences and their live behavior."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pymupdf
import pytest
from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QAction, QPalette
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QLabel,
    QLineEdit,
    QPushButton,
)
from pytestqt.qtbot import QtBot

from frpdf.ui.export_options import ExportOptionsDialog
from frpdf.ui.main_window import MainWindow
from frpdf.ui.preferences import Preferences, read_preferences
from frpdf.ui.preferences_dialog import PreferencesDialog
from frpdf.ui.theme import apply_theme
from frpdf.ui.tool_center import ToolCenter
from frpdf.ui.tool_dialog import ToolDialog


def _settings(path: Path) -> QSettings:
    return QSettings(str(path), QSettings.Format.IniFormat)


@pytest.fixture(autouse=True)
def reset_theme() -> Iterator[None]:
    yield
    apply_theme("system")


def _window(qtbot: QtBot, settings: QSettings) -> MainWindow:
    window = MainWindow(settings)
    qtbot.addWidget(window, before_close_func=lambda widget: widget.set_document(None))
    window.show()
    return window


def _action(window: MainWindow, name: str) -> QAction:
    action = window.findChild(QAction, name)
    assert action is not None
    return action


def _dialog(window: MainWindow) -> PreferencesDialog:
    _action(window, "preferencesAction").trigger()
    dialog = window.findChild(PreferencesDialog, "preferencesDialog")
    assert dialog is not None and dialog.isVisible()
    return dialog


def _directory(dialog: PreferencesDialog) -> QLineEdit:
    field = dialog.findChild(QLineEdit, "defaultSaveDirectory")
    assert field is not None
    return field


def _select(dialog: PreferencesDialog, name: str, value: str) -> None:
    combo = dialog.findChild(QComboBox, name)
    index = combo.findData(value)
    assert index >= 0
    combo.setCurrentIndex(index)


def _submit(qtbot: QtBot, dialog: PreferencesDialog) -> None:
    button = dialog.findChild(QPushButton, "applyPreferences")
    assert button is not None
    qtbot.mouseClick(button, Qt.MouseButton.LeftButton)


def _sample(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with pymupdf.open() as pdf:
        for text in ("First page", "Second page"):
            pdf.new_page().insert_text((60, 70), text)
        pdf.save(path)


def test_settings_apply_to_live_window_and_new_window(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "settings.ini"
    settings = _settings(path)
    settings.setValue("recentFiles", [str(tmp_path / "previous.pdf")])
    window = _window(qtbot, settings)
    _action(window, "toolCenterAction").trigger()
    center = window.findChild(ToolCenter)
    assert center is not None
    center.hide()
    output = tmp_path / "输出文件夹"
    output.mkdir()
    dialog = _dialog(window)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(output))
    browse = dialog.findChild(QPushButton, "browseSaveDirectory")
    assert browse is not None
    qtbot.mouseClick(browse, Qt.MouseButton.LeftButton)
    assert _directory(dialog).text() == str(output)
    _select(dialog, "defaultCompressionPreset", "strong")
    _select(dialog, "renderQuality", "high")
    _select(dialog, "interfaceTheme", "dark")
    _submit(qtbot, dialog)
    qtbot.waitUntil(lambda: window.findChild(PreferencesDialog) is None)

    assert window.view.render_quality == "high"
    app = QApplication.instance()
    assert app.palette().color(QPalette.ColorRole.Window).lightness() < 128
    expect = Preferences(output, "strong", "high", "dark")
    assert read_preferences(_settings(path)) == expect
    assert settings.value("recentFiles") == [str(tmp_path / "previous.pdf")]

    _action(window, "toolCenterAction").trigger()
    card = center.findChild(QPushButton, "compressToolCard")
    qtbot.mouseClick(card, Qt.MouseButton.LeftButton)
    compression = center.findChild(ToolDialog)
    assert compression.findChild(QComboBox, "toolCompressionPreset").currentData() == "strong"
    compression.reject()
    center.close()
    window.close()

    apply_theme("light")
    reopened = _window(qtbot, _settings(path))
    assert reopened.view.render_quality == "high"
    assert app.palette().color(QPalette.ColorRole.Window).lightness() < 128
    dialog = _dialog(reopened)
    assert _directory(dialog).text() == str(output)
    _select(dialog, "renderQuality", "performance")
    _select(dialog, "interfaceTheme", "light")
    qtbot.keyClick(dialog, Qt.Key.Key_Escape)
    qtbot.waitUntil(lambda: reopened.findChild(PreferencesDialog) is None)
    assert read_preferences(_settings(path)) == expect
    assert reopened.view.render_quality == "high"
    assert app.palette().color(QPalette.ColorRole.Window).lightness() < 128


def test_configured_directory_is_used_for_pdf_outputs_and_missing_folder_falls_back(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "input/原件.pdf"
    _sample(source)
    original = source.read_bytes()
    output = tmp_path / "保存位置"
    output.mkdir()
    settings = _settings(tmp_path / "settings.ini")
    settings.setValue("preferences/saveDirectory", str(output))
    window = _window(qtbot, settings)
    assert window.open_path(source)

    suggestions: list[Path] = []

    def choose(parent: object, title: str, suggested: str, mask: str) -> tuple[str, str]:
        initial = Path(suggested)
        suggestions.append(initial)
        if len(suggestions) <= 3:
            return str(initial.with_name(f"结果-{len(suggestions)}.pdf")), ""
        return "", ""

    monkeypatch.setattr(QFileDialog, "getSaveFileName", choose)
    monkeypatch.setattr(ExportOptionsDialog, "exec", lambda _: QDialog.DialogCode.Accepted)
    _action(window, "saveAsAction").trigger()
    assert window.document.path == output / "结果-1.pdf"
    assert window.open_path(source)
    _action(window, "exportPdfAction").trigger()
    _action(window, "extractPagesAction").trigger()

    assert len(suggestions) == 3
    assert all(suggestion.parent == output for suggestion in suggestions)
    for number, count in enumerate((2, 2, 1), 1):
        target = output / f"结果-{number}.pdf"
        with pymupdf.open(target) as stored:
            assert len(stored) == count
            assert stored[0].get_text().strip() == "First page"
        target.unlink()
    assert source.read_bytes() == original
    output.rmdir()
    _action(window, "saveAsAction").trigger()
    assert suggestions[-1] == source

    # Save stays bound to the currently open file.
    _action(window, "rotatePagesRightAction").trigger()
    _action(window, "saveAction").trigger()
    assert len(suggestions) == 4
    with pymupdf.open(source) as saved:
        assert saved[0].rotation == 90


def test_invalid_new_path_leaves_settings_open_and_legacy_values_use_defaults(
    qtbot: QtBot, tmp_path: Path
) -> None:
    settings = _settings(tmp_path / "settings.ini")
    settings.setValue("preferences/saveDirectory", "relative/path")
    settings.setValue("preferences/compressionPreset", "custom")
    settings.setValue("preferences/renderQuality", ["future", "quality"])
    settings.setValue("preferences/theme", "unknown")
    window = _window(qtbot, settings)
    assert read_preferences(settings) == Preferences()
    dialog = _dialog(window)
    _directory(dialog).setText(str(tmp_path / "missing"))
    _select(dialog, "renderQuality", "performance")
    _submit(qtbot, dialog)
    error = dialog.findChild(QLabel, "preferencesError")
    assert error.isVisible() and "文件夹" in error.text()
    assert window.view.render_quality == "balanced"
    assert read_preferences(settings) == Preferences()
    _directory(dialog).clear()
    _submit(qtbot, dialog)
    qtbot.waitUntil(lambda: window.findChild(PreferencesDialog) is None)
    assert window.view.render_quality == "performance"


def test_settings_write_failure_keeps_live_values(qtbot: QtBot, tmp_path: Path) -> None:
    blocked = tmp_path / "file-not-directory"
    blocked.write_bytes(b"keep this file")
    settings = _settings(blocked / "settings.ini")
    window = _window(qtbot, settings)
    dialog = _dialog(window)
    _select(dialog, "renderQuality", "high")
    _submit(qtbot, dialog)
    error = dialog.findChild(QLabel, "preferencesError")
    assert error.isVisible() and "无法保存设置" in error.text()
    assert window.view.render_quality == "balanced"
    assert read_preferences(settings) == Preferences()
    assert blocked.read_bytes() == b"keep this file"

    blocked.rename(tmp_path / "preserved-file")
    blocked.mkdir()
    _submit(qtbot, dialog)
    qtbot.waitUntil(lambda: window.findChild(PreferencesDialog) is None)
    assert window.view.render_quality == "high"
    assert read_preferences(_settings(blocked / "settings.ini")).render_quality == "high"
