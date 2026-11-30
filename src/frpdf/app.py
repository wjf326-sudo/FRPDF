"""Qt application setup and event loop."""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtGui import QFontDatabase, QFontMetrics, QIcon
from PySide6.QtWidgets import QApplication

from frpdf.resources import resource_file
from frpdf.ui.diagnostics import application_diagnostics
from frpdf.ui.main_window import MainWindow

logger = logging.getLogger(__name__)


def create_application() -> QApplication:
    """Create or configure the process-wide application."""
    app = QApplication.instance() or QApplication([])
    if not isinstance(app, QApplication):
        raise RuntimeError("FRPDF 需要 QApplication")
    app.setApplicationName("FRPDF")
    app.setOrganizationName("FRPDF")
    _ensure_interface_glyphs(app)
    icon = resource_file("icons/frpdf.png")
    if icon is not None:
        app.setWindowIcon(QIcon(str(icon)))
    else:
        logger.warning("找不到 FRPDF 图标")
    return app


def _ensure_interface_glyphs(app: QApplication) -> None:
    font = app.font()
    metrics = QFontMetrics(font)
    if all(metrics.inFont(character) for character in "打开文件PDF0123456789"):
        return
    font_file = resource_file("fonts/NotoSansSC-Regular.otf")
    if font_file is None:
        logger.warning("找不到 FRPDF 界面回退字体")
        return
    index = QFontDatabase.addApplicationFont(str(font_file))
    families = QFontDatabase.applicationFontFamilies(index) if index >= 0 else []
    if families:
        font.setFamily(families[0])
        app.setFont(font)


def run(path: Path | None = None) -> int:
    """Show the main window and run Qt's event loop."""
    with application_diagnostics() as report:
        try:
            app = create_application()
            window = MainWindow()
            window.show()
            if path is not None:
                QTimer.singleShot(0, lambda: window.open_path(path))
            return app.exec()
        except Exception as error:
            report(type(error), error, error.__traceback__)
            return 1
