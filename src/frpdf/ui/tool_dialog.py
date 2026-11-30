"""Collect a toolbox request and run its background task from the Qt event loop."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QCloseEvent, QDesktopServices, QDragEnterEvent, QDragMoveEvent, QDropEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from frpdf.cli import TOOL_COMMANDS
from frpdf.core.tools.models import ToolError
from frpdf.core.tools.output import ensure_distinct_output
from frpdf.core.tools.worker import ToolTask
from frpdf.ui.preferences import available_directory
from frpdf.ui.tool_options import ToolOptions

_PATH_ROLE = Qt.ItemDataRole.UserRole
_RANGE_ROLE = _PATH_ROLE + 1
_FILE_KEY_ROLE = _PATH_ROLE + 2


class _FileList(QListWidget):
    paths_dropped = Signal(list)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            self._accept_local_drop(event)
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        if event.mimeData().hasUrls():
            self._accept_local_drop(event)
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        if event.mimeData().hasUrls():
            paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
            if self.isEnabled() and paths:
                self.paths_dropped.emit(paths)
            self._accept_local_drop(event)
        else:
            super().dropEvent(event)

    def _accept_local_drop(self, event: QDropEvent) -> None:
        if self.isEnabled() and any(url.isLocalFile() for url in event.mimeData().urls()):
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        else:
            event.ignore()


class ToolDialog(QDialog):
    """Collect local inputs and publish the completed task without blocking the UI."""

    def __init__(
        self,
        tool: str,
        parent: QWidget | None = None,
        *,
        compression_preset: str = "recommended",
        output_directory: Path | None = None,
    ) -> None:
        super().__init__(parent)
        self._tool = tool
        self._run = TOOL_COMMANDS[tool].run
        self._task: ToolTask | None = None
        self._closing = False
        self._cancelling = False
        self._suggestion = ""
        self._output_directory = output_directory
        self._folder: Path | None = None
        self._target: Path | None = None
        self._target_directory = False
        self._next_file_key = 0
        self._passwords: dict[int, str] = {}

        titles = {
            "merge": self.tr("合并 PDF"),
            "split": self.tr("拆分 PDF"),
            "extract": self.tr("提取页面"),
            "rotate": self.tr("批量旋转"),
            "compress": self.tr("压缩 PDF"),
            "to-images": self.tr("PDF 转图片"),
            "to-word": self.tr("PDF 转 Word"),
            "to-excel": self.tr("PDF 转 Excel"),
        }
        self.setWindowTitle(titles[tool])
        self.resize(640, 560)
        layout = QVBoxLayout(self)
        self._options = ToolOptions(tool, self, compression_preset=compression_preset)
        layout.addWidget(self._make_files(), stretch=1)
        layout.addWidget(self._options)

        self._output_label = QLabel()
        self._output = QLineEdit()
        self._output.setObjectName("toolOutput")
        self._output_label.setBuddy(self._output)
        self._browse = QPushButton(self.tr("浏览…"))
        self._browse.setObjectName("toolBrowse")
        self._browse.clicked.connect(self._choose_output)
        output_row = QHBoxLayout()
        output_row.addWidget(self._output_label)
        output_row.addWidget(self._output, stretch=1)
        output_row.addWidget(self._browse)
        layout.addLayout(output_row)

        self._progress = QProgressBar()
        self._progress.setObjectName("toolProgress")
        layout.addWidget(self._progress)
        self._status = QLabel()
        self._status.setObjectName("toolStatus")
        self._status.setTextFormat(Qt.TextFormat.PlainText)
        self._status.setWordWrap(True)
        layout.addWidget(self._status)
        self._details = QPlainTextEdit()
        self._details.setObjectName("toolDetails")
        self._details.setReadOnly(True)
        self._details.setMaximumHeight(90)
        self._details.hide()
        layout.addWidget(self._details)

        self._open_folder = QPushButton(self.tr("打开所在文件夹"))
        self._open_folder.setObjectName("toolOpenFolder")
        self._open_folder.clicked.connect(self._open_output_folder)
        self._start = QPushButton(self.tr("开始"))
        self._start.setObjectName("toolStart")
        self._start.clicked.connect(self._start_task)
        self._cancel = QPushButton(self.tr("取消任务"))
        self._cancel.setObjectName("toolCancel")
        self._cancel.clicked.connect(self._cancel_task)
        close = QPushButton(self.tr("关闭"))
        close.clicked.connect(self.reject)
        actions = QHBoxLayout()
        actions.addWidget(self._open_folder)
        actions.addStretch()
        actions.addWidget(self._start)
        actions.addWidget(self._cancel)
        actions.addWidget(close)
        layout.addLayout(actions)

        self._timer = QTimer(self)
        self._timer.setInterval(35)
        self._timer.timeout.connect(self._poll_task)
        self._output.textChanged.connect(self._update_buttons)
        self._options.output_kind_changed.connect(self._refresh_output)
        self._files.currentItemChanged.connect(self._load_file_details)
        self._files.model().rowsMoved.connect(self._refresh_output)
        self._refresh_output()

    def _make_files(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        self._files = _FileList()
        self._files.setObjectName("toolFiles")
        self._files.setAccessibleName(self.tr("要处理的 PDF 文件"))
        self._files.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self._files.setDefaultDropAction(Qt.DropAction.MoveAction)
        self._files.setMinimumHeight(100)
        self._files.paths_dropped.connect(self._add_dropped)
        layout.addWidget(self._files, stretch=1)

        controls = QHBoxLayout()
        self._add = QPushButton(self.tr("添加文件…"))
        self._add.setObjectName("toolAddFiles")
        self._add.clicked.connect(self._choose_files)
        self._remove = QPushButton(self.tr("移除"))
        self._remove.setObjectName("toolRemoveFile")
        self._remove.clicked.connect(self._remove_file)
        self._up = QPushButton(self.tr("上移"))
        self._up.setObjectName("toolMoveUp")
        self._up.clicked.connect(lambda: self._move_file(-1))
        self._down = QPushButton(self.tr("下移"))
        self._down.setObjectName("toolMoveDown")
        self._down.clicked.connect(lambda: self._move_file(1))
        for button in (self._add, self._remove, self._up, self._down):
            controls.addWidget(button)
        controls.addStretch()
        layout.addLayout(controls)

        details = QFormLayout()
        self._range = QLineEdit()
        self._range.setObjectName("toolFileRange")
        self._range.setPlaceholderText(self.tr("全部页面，例如 1-3,5,8-"))
        self._range.textChanged.connect(lambda value: self._set_file_detail(_RANGE_ROLE, value))
        details.addRow(self.tr("所选文件的页码范围"), self._range)
        details.setRowVisible(self._range, self._options.per_file_ranges)
        self._password = QLineEdit()
        self._password.setObjectName("toolFilePassword")
        self._password.setEchoMode(QLineEdit.EchoMode.Password)
        self._password.setPlaceholderText(self.tr("仅对有密码的文件填写"))
        self._password.textChanged.connect(self._set_file_password)
        details.addRow(self.tr("所选文件的打开密码"), self._password)
        layout.addLayout(details)
        return panel

    def add_paths(self, paths: Iterable[Path]) -> None:
        """Add local PDF files in the provided order."""
        if self._task is not None:
            return
        first = self._files.count()
        for path in paths:
            if path.suffix.casefold() != ".pdf" or not path.is_file():
                continue
            absolute = str(path.absolute())
            item = QListWidgetItem(path.name)
            item.setToolTip(absolute)
            item.setData(_PATH_ROLE, absolute)
            item.setData(_FILE_KEY_ROLE, self._next_file_key)
            self._next_file_key += 1
            self._files.addItem(item)
        if self._files.count() > first and self._files.currentRow() < 0:
            self._files.setCurrentRow(first)
        self._refresh_output()

    def _add_dropped(self, paths: list[str]) -> None:
        self.add_paths(Path(path) for path in paths)

    def _choose_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self, self.tr("选择要处理的 PDF"), "", self.tr("PDF 文件 (*.pdf)")
        )
        self._add_dropped(paths)

    def _remove_file(self) -> None:
        row = self._files.currentRow()
        if row >= 0:
            item = self._files.takeItem(row)
            self._passwords.pop(item.data(_FILE_KEY_ROLE), None)
            self._refresh_output()

    def _move_file(self, offset: int) -> None:
        row = self._files.currentRow()
        destination = row + offset
        if row >= 0 and 0 <= destination < self._files.count():
            self._files.insertItem(destination, self._files.takeItem(row))
            self._files.setCurrentRow(destination)
            self._refresh_output()

    def _load_file_details(
        self, current: QListWidgetItem | None, previous: QListWidgetItem | None
    ) -> None:
        with QSignalBlocker(self._range), QSignalBlocker(self._password):
            self._range.setText(current.data(_RANGE_ROLE) or "" if current else "")
            password = self._passwords.get(current.data(_FILE_KEY_ROLE), "") if current else ""
            self._password.setText(password)
        self._update_buttons()

    def _set_file_detail(self, role: int, value: str) -> None:
        if (item := self._files.currentItem()) is not None:
            item.setData(role, value)

    def _set_file_password(self, password: str) -> None:
        if (item := self._files.currentItem()) is not None:
            # Keep the password out of Qt's serialized drag-and-drop item data.
            self._passwords[item.data(_FILE_KEY_ROLE)] = password

    def _is_directory(self) -> bool:
        return self._options.directory_output(self._files.count())

    def _suggested_parent(self) -> Path | None:
        if (preferred := available_directory(self._output_directory)) is not None:
            return preferred
        if self._files.count():
            return Path(self._files.item(0).data(_PATH_ROLE)).parent
        return None

    def _suggested_name(self, directory: bool) -> str:
        names = {
            "merge": self.tr("合并"),
            "split": self.tr("拆分"),
            "extract": self.tr("提取"),
            "rotate": self.tr("旋转"),
            "compress": self.tr("压缩"),
            "to-images": self.tr("图片"),
            "to-word": self.tr("Word"),
            "to-excel": self.tr("Excel"),
        }
        name = names[self._tool]
        if self._files.count() == 1:
            stem = Path(self._files.item(0).data(_PATH_ROLE)).stem
            name = f"{stem}_{name}"
        return name if directory else name + self._options.output_suffix

    def _refresh_output(self) -> None:
        directory = self._is_directory()
        self._output_label.setText(self.tr("输出文件夹") if directory else self.tr("输出文件"))
        if self._output.text() in ("", self._suggestion):
            suggestion = ""
            parent = self._suggested_parent() if self._files.count() else None
            if parent is not None:
                suggestion = str(parent / self._suggested_name(directory))
            self._output.setText(suggestion)
            self._suggestion = suggestion
        self._update_buttons()

    def _choose_output(self) -> None:
        current = self._output.text().strip()
        if self._is_directory():
            parent = Path(current).parent if current else self._suggested_parent()
            path = QFileDialog.getExistingDirectory(
                self, self.tr("选择新输出文件夹的上一级"), str(parent) if parent else ""
            )
            if path:
                self._output.setText(str(Path(path) / self._suggested_name(True)))
            return
        suffix = self._options.output_suffix
        mask = self.tr("{format} 文件 (*{suffix})").format(format=suffix[1:].upper(), suffix=suffix)
        parent = self._suggested_parent() if not current else None
        path, _ = QFileDialog.getSaveFileName(
            self,
            self.tr("选择输出文件"),
            current or (str(parent) if parent else ""),
            mask,
            options=QFileDialog.Option.DontConfirmOverwrite,
        )
        if path:
            self._output.setText(path)

    def _update_buttons(self) -> None:
        idle = self._task is None
        row = self._files.currentRow()
        count = self._files.count()
        for widget in (self._files, self._options, self._output, self._browse, self._add):
            widget.setEnabled(idle)
        self._remove.setEnabled(idle and row >= 0)
        self._up.setEnabled(idle and row > 0)
        self._down.setEnabled(idle and 0 <= row < count - 1)
        self._range.setEnabled(idle and row >= 0)
        self._password.setEnabled(idle and row >= 0)
        self._start.setEnabled(idle and bool(count and self._output.text().strip()))
        self._cancel.setEnabled(not idle and not self._cancelling)
        self._open_folder.setEnabled(idle and self._folder is not None)

    def _start_task(self) -> None:
        target_text = self._output.text().strip()
        if self._task is not None or not self._files.count() or not target_text:
            return
        self._folder = None
        self._details.clear()
        self._details.hide()
        self._update_buttons()
        directory = self._is_directory()
        target = Path(target_text).absolute()
        if not directory:
            suffix = self._options.output_suffix
            alternatives = {".jpg": ".jpeg", ".tiff": ".tif"}
            if target.suffix.casefold() not in (suffix, alternatives.get(suffix)):
                target = target.with_name(target.name + suffix)
                self._output.setText(str(target))
        items = [self._files.item(row) for row in range(self._files.count())]
        inputs = tuple(Path(item.data(_PATH_ROLE)) for item in items)
        ranges = tuple((item.data(_RANGE_ROLE) or "").strip() or None for item in items)
        passwords = tuple(self._passwords.get(item.data(_FILE_KEY_ROLE)) or None for item in items)
        try:
            spec = self._options.spec(inputs, target, ranges, passwords, False)
            ensure_distinct_output(spec)
            if target.exists():
                if directory or target.is_dir():
                    raise ToolError(self.tr("输出位置已存在，请指定新位置。"))
                response = QMessageBox.question(
                    self,
                    self.tr("替换输出文件"),
                    self.tr("输出文件已存在。要替换 {name} 吗？").format(name=target.name),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if response != QMessageBox.StandardButton.Yes:
                    return
                spec = replace(spec, overwrite=True)
            self._task = ToolTask(self._run, spec)
        except (RuntimeError, OSError, ValueError) as error:
            self._status.setText(self.tr("无法开始任务。{error}").format(error=error))
            return
        self._target = target
        self._target_directory = directory
        self._cancelling = False
        self._progress.setRange(0, 0)
        self._status.setText(self.tr("正在准备任务…"))
        self._update_buttons()
        self._timer.start()

    def _cancel_task(self) -> None:
        if self._task is not None and not self._cancelling:
            self._cancelling = True
            self._task.cancel()
            self._status.setText(self.tr("正在取消任务…"))
            self._update_buttons()

    def _poll_task(self) -> None:
        task = self._task
        if task is None:
            return
        for update in task.poll():
            if not self._cancelling:
                self._progress.setRange(0, update.total)
                self._progress.setValue(update.done)
                if update.message:
                    self._status.setText(update.message)
        if not task.finished:
            return
        self._timer.stop()
        self._task = None
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        if task.cancelled:
            self._status.setText(self.tr("任务已取消"))
        elif task.error is not None:
            self._status.setText(self.tr("任务失败。{error}").format(error=task.error))
        elif task.result is not None:
            outputs = task.result.outputs
            self._progress.setValue(100)
            self._status.setText(self.tr("已完成，生成 {count} 个文件").format(count=len(outputs)))
            if task.result.messages:
                self._details.setPlainText("\n".join(task.result.messages))
                self._details.show()
            if outputs and self._target is not None:
                self._folder = self._target if self._target_directory else self._target.parent
        self._update_buttons()
        if self._closing:
            super().reject()

    def _open_output_folder(self) -> None:
        if self._folder is not None and not QDesktopServices.openUrl(
            QUrl.fromLocalFile(str(self._folder))
        ):
            self._status.setText(self.tr("无法打开输出文件夹。"))

    def reject(self) -> None:
        """Cancel an active task before closing the dialog."""
        if self._task is not None:
            self._closing = True
            self._cancel_task()
            return
        super().reject()

    def closeEvent(self, event: QCloseEvent) -> None:
        """Keep the event loop alive until worker cancellation finishes."""
        if self._task is not None:
            event.ignore()
            self.reject()
        else:
            super().closeEvent(event)
