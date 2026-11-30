"""Exercise unexpected Qt errors and local log handling."""

import logging
import os
import sys
from pathlib import Path

import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QPlainTextEdit, QPushButton
from pytestqt.qtbot import QtBot

from frpdf import app
from frpdf.platform.paths import app_data_directory, log_directory
from frpdf.ui import diagnostics


def test_log_directory_uses_user_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    variable = "LOCALAPPDATA" if os.name == "nt" else "XDG_STATE_HOME"
    monkeypatch.setenv(variable, str(tmp_path))
    assert app_data_directory() == tmp_path / "FRPDF"
    assert log_directory() == tmp_path / "FRPDF" / "logs"


def test_rotating_logs_restore_prior_logger_and_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(diagnostics, "_LOG_BYTES", 220)
    monkeypatch.setattr(diagnostics, "_LOG_BACKUPS", 2)
    app_logger = logging.getLogger("frpdf")
    level, handlers, hook = app_logger.level, app_logger.handlers.copy(), sys.excepthook
    with (
        pytest.raises(RuntimeError, match="release scope"),
        diagnostics.application_diagnostics(tmp_path),
    ):
        for index in range(10):
            app_logger.info("第 %d 项 %s", index, "x" * 100)
        raise RuntimeError("release scope")
    assert app_logger.level == level
    assert app_logger.handlers == handlers
    assert sys.excepthook is hook
    current = tmp_path / "frpdf.log"
    assert "第 9 项" in current.read_text(encoding="utf-8")
    assert len(list(tmp_path.glob("frpdf.log.*"))) == 2
    assert all(path.stat().st_size <= 220 for path in tmp_path.iterdir())
    current.rename(tmp_path / "released.log")


def test_blocked_log_directory_falls_back_to_stream(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    blocked = tmp_path / "file"
    blocked.touch()
    with diagnostics.application_diagnostics(blocked):
        logging.getLogger("frpdf").info("仍可使用程序")
    assert "仍可使用程序" in capsys.readouterr().err

    with monkeypatch.context() as frozen:
        frozen.setattr(sys, "stderr", None)
        with diagnostics.application_diagnostics(blocked):
            logging.getLogger("frpdf").info("编译版无终端也继续运行")


def test_ui_exception_dialog_copies_details(qtbot: QtBot, tmp_path: Path) -> None:
    result: list[tuple[str, str, bool]] = []

    def explode() -> None:
        raise ValueError("界面回调出错")

    def inspect_dialog() -> None:
        for widget in QApplication.topLevelWidgets():
            if not isinstance(widget, diagnostics.ErrorDialog) or not widget.isVisible():
                continue
            details = widget.findChild(QPlainTextEdit, "errorDetails")
            copy = widget.findChild(QPushButton, "copyErrorDetails")
            if details is not None and copy is not None:
                qtbot.mouseClick(copy, Qt.MouseButton.LeftButton)
                result.append(
                    (details.toPlainText(), QApplication.clipboard().text(), details.isReadOnly())
                )
            widget.reject()

    timer = QTimer()
    timer.timeout.connect(inspect_dialog)
    with diagnostics.application_diagnostics(tmp_path):
        timer.start(10)
        QTimer.singleShot(0, explode)
        try:
            qtbot.waitUntil(lambda: bool(result), timeout=2500)
        finally:
            timer.stop()
    details, copied, read_only = result[0]
    assert "ValueError: 界面回调出错" in details
    assert details == copied and read_only
    assert "ValueError: 界面回调出错" in (tmp_path / "frpdf.log").read_text(encoding="utf-8")


def test_startup_error_returns_one_and_reports(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken_window() -> None:
        raise RuntimeError("无法初始化主窗口")

    def dismiss_dialog(dialog: diagnostics.ErrorDialog) -> int:
        return dialog.result()

    monkeypatch.setattr(app, "MainWindow", broken_window)
    monkeypatch.setattr(diagnostics.ErrorDialog, "exec", dismiss_dialog)
    monkeypatch.setattr(diagnostics, "log_directory", lambda: tmp_path)
    assert app.run() == 1
    assert "无法初始化主窗口" in (tmp_path / "frpdf.log").read_text(encoding="utf-8")
