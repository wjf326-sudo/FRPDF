"""Incremental text search and navigation controls for the reader."""

from __future__ import annotations

import logging
from time import monotonic

from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QLabel, QLineEdit, QToolBar

from frpdf.core.document import PdfDocument, Rect
from frpdf.ui.viewer.page_view import PageView

logger = logging.getLogger(__name__)

_MAX_PAGES_PER_BATCH = 32


class FindToolbar(QToolBar):
    """Search a PDF in short UI-thread batches and reveal each selected result."""

    def __init__(self, view: PageView) -> None:
        super().__init__()
        self.setWindowTitle(self.tr("查找"))
        self.setObjectName("findToolbar")
        self.setMovable(False)
        self._view = view
        self._document: PdfDocument | None = None
        self._query = ""
        self._start_page = 0
        self._scanned = 0
        self._failed = 0
        self._results: list[tuple[int, Rect]] = []
        self._current = -1

        self._input = QLineEdit()
        self._input.setObjectName("findInput")
        self._input.setAccessibleName(self.tr("查找文字"))
        self._input.setPlaceholderText(self.tr("查找文字"))
        self._input.setClearButtonEnabled(True)
        self.addWidget(self._input)
        self._previous = self.addAction(self.tr("上一个"), self._go_previous)
        self._previous.setObjectName("findPreviousAction")
        self._next = self.addAction(self.tr("下一个"), self._go_next)
        self._next.setObjectName("findNextAction")
        self._status = QLabel()
        self._status.setObjectName("findStatus")
        self.addWidget(self._status)
        self.addAction(self.tr("关闭查找"), self.close_find)

        self._scan_timer = QTimer(self)
        self._scan_timer.setSingleShot(True)
        self._scan_timer.timeout.connect(self._scan_batch)
        self._input.textChanged.connect(self._start_search)
        self._input.returnPressed.connect(self._go_next)
        previous = QShortcut(self._input)
        previous.setKeys([QKeySequence("Shift+Return"), QKeySequence("Shift+Enter")])
        previous.setContext(Qt.ShortcutContext.WidgetShortcut)
        previous.activated.connect(self._go_previous)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self).activated.connect(self.close_find)
        self._sync_status()
        self.hide()

    def set_document(self, document: PdfDocument | None) -> None:
        """Invalidate all pending work when the reader switches documents."""
        self._document = document
        self._clear()
        self.hide()

    def open_find(self) -> None:
        """Show the search field and give it keyboard focus."""
        if self._document is not None:
            self.show()
            self._input.setFocus()
            self._input.selectAll()

    def close_find(self) -> None:
        """Stop searching, remove highlights and return focus to the reader."""
        self._clear()
        self.hide()
        self._view.setFocus()

    def _clear(self) -> None:
        with QSignalBlocker(self._input):
            self._input.clear()
        self._start_search("")

    def _start_search(self, text: str) -> None:
        self._scan_timer.stop()
        self._view.clear_search_matches()
        self._query = text.strip()
        self._start_page = max(self._view.page_index, 0)
        self._scanned = 0
        self._failed = 0
        self._results.clear()
        self._current = -1
        if self._scanning():
            self._scan_timer.start(140)
        self._sync_status()

    def _scanning(self) -> bool:
        doc = self._document
        return bool(
            self._query and doc is not None and not doc.is_closed and self._scanned < doc.page_count
        )

    def _scan_batch(self) -> None:
        doc = self._document
        if doc is None or doc.is_closed or not self._query:
            return
        count = doc.page_count
        deadline = monotonic() + 0.012
        for _ in range(min(_MAX_PAGES_PER_BATCH, count - self._scanned)):
            page = (self._start_page + self._scanned) % count
            self._scanned += 1
            try:
                matches = doc.search_page(page, self._query)
            except (RuntimeError, ValueError):
                self._failed += 1
                logger.exception("无法查找 PDF 第 %s 页", page + 1)
            else:
                if matches:
                    self._view.set_search_page_matches(page, matches)
                    self._results.extend((page, rect) for rect in matches)
                    if self._current < 0:
                        self._reveal(0)
                        break
            if monotonic() >= deadline:
                break
        if self._scanning():
            self._scan_timer.start(1)
        self._sync_status()

    def _go_previous(self) -> None:
        self._navigate(-1)

    def _go_next(self) -> None:
        self._navigate(1)

    def _navigate(self, offset: int) -> None:
        count = len(self._results)
        if count < 2:
            return
        candidate = self._current + offset
        if not 0 <= candidate < count and self._scanning():
            return
        self._reveal(candidate % count)
        self._sync_status()

    def _reveal(self, index: int) -> None:
        self._current = index
        self._view.reveal_search_match(*self._results[index])

    def _sync_status(self) -> None:
        count = len(self._results)
        scanning = self._scanning()
        self._previous.setEnabled(count > 1 and (self._current > 0 or not scanning))
        self._next.setEnabled(count > 1 and (self._current < count - 1 or not scanning))
        if count:
            text = self.tr("{current} / {total}").format(current=self._current + 1, total=count)
            if scanning:
                text = self.tr("{matches} · 正在查找…").format(matches=text)
        elif scanning:
            text = self.tr("正在查找…")
        else:
            text = self.tr("未找到匹配项") if self._query else ""
        if self._failed:
            text = self.tr("{matches} · 部分页面无法查找").format(matches=text)
        self._status.setText(text)
