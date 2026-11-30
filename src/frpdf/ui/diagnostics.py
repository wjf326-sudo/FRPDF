"""Local rotating logs and error reporting for the Qt application."""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path
from traceback import format_exception
from types import TracebackType

from PySide6.QtCore import QThread
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QLabel,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from frpdf.platform.paths import log_directory

logger = logging.getLogger(__name__)

_LOG_BYTES = 1024 * 1024
_LOG_BACKUPS = 3
type ExceptionReporter = Callable[[type[BaseException], BaseException, TracebackType | None], None]


class ErrorDialog(QDialog):
    """Show an error with selectable details and a clipboard action."""

    def __init__(self, details: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("errorDialog")
        self.setWindowTitle(self.tr("程序出错"))
        self.resize(620, 340)

        layout = QVBoxLayout(self)
        summary = QLabel(self.tr("FRPDF 遇到意外错误。你可以复制详情排查问题。"))
        summary.setWordWrap(True)
        layout.addWidget(summary)

        self._details = QPlainTextEdit(details)
        self._details.setObjectName("errorDetails")
        self._details.setAccessibleName(self.tr("错误详情"))
        self._details.setReadOnly(True)
        layout.addWidget(self._details)

        buttons = QDialogButtonBox()
        copy = buttons.addButton(self.tr("复制详情"), QDialogButtonBox.ButtonRole.ActionRole)
        copy.setObjectName("copyErrorDetails")
        copy.clicked.connect(self._copy_details)
        close = buttons.addButton(self.tr("关闭"), QDialogButtonBox.ButtonRole.RejectRole)
        close.setDefault(True)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _copy_details(self) -> None:
        QApplication.clipboard().setText(self._details.toPlainText())


def _create_log_handler(directory: Path | None) -> logging.Handler:
    try:
        if directory is None:
            directory = log_directory()
        directory.mkdir(parents=True, exist_ok=True)
        handler: logging.Handler = RotatingFileHandler(
            directory / "frpdf.log",
            maxBytes=_LOG_BYTES,
            backupCount=_LOG_BACKUPS,
            encoding="utf-8",
            errors="backslashreplace",
        )
    except (OSError, RuntimeError):
        if sys.stderr is None:
            handler = logging.NullHandler()
        else:
            handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    return handler


@contextmanager
def application_diagnostics(directory: Path | None = None) -> Iterator[ExceptionReporter]:
    """Install logging and the GUI exception hook for the current application run."""
    app_logger = logging.getLogger("frpdf")
    previous_level = app_logger.level
    previous_hook = sys.excepthook
    handler = _create_log_handler(directory)
    showing = False

    def report(
        kind: type[BaseException], error: BaseException, trace: TracebackType | None
    ) -> None:
        nonlocal showing
        if not isinstance(error, Exception):
            previous_hook(kind, error, trace)
            return
        logger.error("未处理的异常", exc_info=(kind, error, trace))
        app = QApplication.instance()
        if showing or not isinstance(app, QApplication) or QThread.currentThread() != app.thread():
            return

        showing = True
        try:
            details = "".join(format_exception(kind, error, trace))
            ErrorDialog(details, app.activeWindow()).exec()
        except Exception:
            logger.exception("无法显示错误对话框")
        finally:
            showing = False

    app_logger.addHandler(handler)
    app_logger.setLevel(min(previous_level or logging.INFO, logging.INFO))
    sys.excepthook = report
    try:
        yield report
    finally:
        sys.excepthook = previous_hook
        app_logger.setLevel(previous_level)
        app_logger.removeHandler(handler)
        handler.close()
