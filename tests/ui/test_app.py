"""Smoke checks for the real application entry point and window."""

from pathlib import Path

import pytest
from PySide6.QtCore import QSettings, QTimer
from PySide6.QtGui import QFontMetrics
from pytestqt.qtbot import QtBot

from frpdf.__main__ import main
from frpdf.app import create_application, run
from frpdf.resources import resource_file
from frpdf.ui.main_window import MainWindow


def test_entry_point_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as result:
        main(["--version"])
    assert result.value.code == 0
    assert capsys.readouterr().out.startswith("FRPDF ")


def test_application_shows_main_window(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    app = create_application()
    assert resource_file("icons/frpdf.png") is not None
    assert not app.windowIcon().isNull()
    metrics = QFontMetrics(app.font())
    assert all(metrics.inFont(character) for character in "打开文件PDF0123456789")

    displayed: list[tuple[str, bool]] = []

    def inspect_window() -> None:
        for widget in app.topLevelWidgets():
            if isinstance(widget, MainWindow) and widget.isVisible():
                displayed.append((widget.windowTitle(), not widget.windowIcon().isNull()))
        app.quit()

    QTimer.singleShot(0, inspect_window)
    assert run() == 0
    assert displayed == [("FRPDF", True)]


def test_default_window_settings_live_in_app_data(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    window = MainWindow()
    qtbot.addWidget(window)
    sample = Path(__file__).resolve().parents[1] / "corpus" / "synthetic" / "rotated_90.pdf"
    assert window.open_path(sample)

    config = tmp_path / "FRPDF" / "settings.ini"
    recent = QSettings(str(config), QSettings.Format.IniFormat)
    recent.sync()
    assert config.is_file()
    assert recent.value("recentFiles", [], type=list) == [str(sample)]
