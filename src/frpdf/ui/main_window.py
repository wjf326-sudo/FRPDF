"""Main editor window and reader controls."""

from __future__ import annotations

import logging
from collections.abc import Callable
from os.path import abspath, normcase, normpath
from pathlib import Path

from PySide6.QtCore import QSettings, QSignalBlocker, Qt
from PySide6.QtGui import QCloseEvent, QDragEnterEvent, QDropEvent, QKeySequence
from PySide6.QtWidgets import (
    QDialog,
    QDockWidget,
    QFileDialog,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QStackedWidget,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from frpdf.core import pages
from frpdf.core.document import PdfDocument, PdfInvalidPassword, PdfOpenError, PdfPasswordRequired
from frpdf.core.export import EncryptionChoice, PdfSaveError, SaveOptions, export_pdf, save_document
from frpdf.core.objects import PageObject
from frpdf.core.page_ranges import parse_page_ranges
from frpdf.platform.paths import app_data_directory
from frpdf.ui.about_dialog import AboutDialog
from frpdf.ui.editor.block_tools import TextBlockTools
from frpdf.ui.editor.controller import TextEditingController
from frpdf.ui.editor.format_toolbar import TextFormatToolbar
from frpdf.ui.editor.object_options import ObjectProperties
from frpdf.ui.editor.object_tools import ObjectEditingController
from frpdf.ui.export_options import ExportOptionsDialog
from frpdf.ui.panels.thumbnails import ThumbnailPanel
from frpdf.ui.preferences import (
    Preferences,
    available_directory,
    read_preferences,
    write_preferences,
)
from frpdf.ui.preferences_dialog import PreferencesDialog
from frpdf.ui.theme import apply_theme
from frpdf.ui.tool_center import ToolCenter
from frpdf.ui.user_guide import UserGuideDialog
from frpdf.ui.viewer.find_toolbar import FindToolbar
from frpdf.ui.viewer.page_view import PageView

logger = logging.getLogger(__name__)


class MainWindow(QMainWindow):
    """Own the active document and expose the reader controls."""

    def __init__(self, settings: QSettings | None = None) -> None:
        super().__init__()
        self.setWindowTitle("FRPDF")
        self.resize(1100, 750)
        self._document: PdfDocument | None = None
        self._tool_center: ToolCenter | None = None
        self._settings = (
            settings
            if settings is not None
            else QSettings(str(app_data_directory() / "settings.ini"), QSettings.Format.IniFormat)
        )
        self._preferences = read_preferences(self._settings)
        apply_theme(self._preferences.theme)
        self.setAcceptDrops(True)

        self._empty = QWidget()
        self._empty.setAcceptDrops(False)
        empty_layout = QVBoxLayout(self._empty)
        empty_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        open_button = QPushButton(self.tr("打开 PDF…"))
        open_button.clicked.connect(self._choose_file)
        empty_layout.addWidget(open_button, alignment=Qt.AlignmentFlag.AlignCenter)
        tools_button = QPushButton(self.tr("工具中心…"))
        tools_button.setObjectName("toolCenterButton")
        tools_button.clicked.connect(self._open_tool_center)
        empty_layout.addWidget(tools_button, alignment=Qt.AlignmentFlag.AlignCenter)
        self.view = PageView()
        self.view.set_render_quality(self._preferences.render_quality)
        self.text_editing = TextEditingController(self.view)
        self.text_block_tools = TextBlockTools(self.text_editing)
        self.object_editing = ObjectEditingController(self.text_editing, self.text_block_tools)
        self.object_editing.set_output_directory(self._preferences.save_directory)
        self.text_editing.status_message.connect(self._show_text_status)
        self.object_editing.status_message.connect(self._show_text_status)
        self.object_editing.document_changed.connect(self._refresh_object_pages)
        self.view.setAcceptDrops(False)
        self.view.viewport().setAcceptDrops(False)
        self._content = QStackedWidget()
        self._content.addWidget(self._empty)
        self._content.addWidget(self.view)
        self.setCentralWidget(self._content)

        self.object_properties = ObjectProperties(self)
        self._object_dock = QDockWidget(self.tr("对象属性"), self)
        self._object_dock.setObjectName("objectPropertiesDock")
        self._object_dock.setAllowedAreas(Qt.DockWidgetArea.RightDockWidgetArea)
        self._object_dock.setFeatures(QDockWidget.DockWidgetFeature.NoDockWidgetFeatures)
        self._object_dock.setWidget(self.object_properties)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self._object_dock)
        self._object_dock.hide()
        self.object_properties.bounds_requested.connect(self.object_editing.set_bounds)
        self.object_editing.selection_changed.connect(self._show_object_properties)

        file_menu = self.menuBar().addMenu(self.tr("文件"))
        open_action = file_menu.addAction(self.tr("打开…"), self._choose_file)
        open_action.setObjectName("openFileAction")
        open_action.setShortcut(QKeySequence(QKeySequence.StandardKey.Open))
        self._recent_menu = file_menu.addMenu(self.tr("最近打开"))
        self._recent_menu.setObjectName("recentFilesMenu")
        self._refresh_recent_menu()
        file_menu.addSeparator()
        self._save_action = file_menu.addAction(self.tr("保存"), self._save_document)
        self._save_action.setObjectName("saveAction")
        self._save_action.setShortcut(QKeySequence(QKeySequence.StandardKey.Save))
        self._save_as_action = file_menu.addAction(self.tr("另存为…"), self._save_document_as)
        self._save_as_action.setObjectName("saveAsAction")
        self._save_as_action.setShortcut(QKeySequence("Ctrl+Shift+S"))
        self._export_action = file_menu.addAction(self.tr("导出 PDF…"), self._export_document)
        self._export_action.setObjectName("exportPdfAction")
        file_menu.addSeparator()
        preferences_action = file_menu.addAction(self.tr("设置…"), self._open_preferences)
        preferences_action.setObjectName("preferencesAction")
        self._save_action.setEnabled(False)
        self._save_as_action.setEnabled(False)
        self._export_action.setEnabled(False)
        edit_menu = self.menuBar().addMenu(self.tr("编辑"))
        self._undo_action = edit_menu.addAction(self.tr("撤销"), self._undo)
        self._undo_action.setObjectName("undoAction")
        self._undo_action.setShortcut(QKeySequence("Ctrl+Z"))
        self._undo_action.setEnabled(False)
        self._redo_action = edit_menu.addAction(self.tr("重做"), self._redo)
        self._redo_action.setObjectName("redoAction")
        self._redo_action.setShortcuts([QKeySequence("Ctrl+Y"), QKeySequence("Ctrl+Shift+Z")])
        self._redo_action.setEnabled(False)
        edit_menu.addSeparator()
        self._insert_image_action = edit_menu.addAction(
            self.tr("插入图片…"), self._choose_page_image
        )
        self._insert_image_action.setObjectName("insertImageAction")
        self._insert_image_action.setEnabled(False)
        self._background_objects_action = edit_menu.addAction(self.tr("显示页面背景对象"))
        self._background_objects_action.setObjectName("showPageBackgroundObjectsAction")
        self._background_objects_action.setCheckable(True)
        self._background_objects_action.setEnabled(False)
        self._background_objects_action.toggled.connect(self.object_editing.set_show_backgrounds)
        self._document_status = QLabel()
        self._document_status.setObjectName("documentStatus")
        self.statusBar().addPermanentWidget(self._document_status)
        self._document_status.hide()

        self._thumbnails = ThumbnailPanel()
        self._thumbnails.page_requested.connect(self.view.goto_page)
        self._thumbnails.order_requested.connect(self._move_pages)
        self._thumbnail_dock = QDockWidget(self.tr("页面缩略图"), self)
        self._thumbnail_dock.setObjectName("thumbnailDock")
        self._thumbnail_dock.setAllowedAreas(Qt.DockWidgetArea.LeftDockWidgetArea)
        self._thumbnail_dock.setFeatures(QDockWidget.DockWidgetFeature.NoDockWidgetFeatures)
        self._thumbnail_dock.setMinimumWidth(144)
        self._thumbnail_dock.setWidget(self._thumbnails)
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self._thumbnail_dock)
        self.resizeDocks([self._thumbnail_dock], [160], Qt.Orientation.Horizontal)
        self._thumbnail_dock.hide()

        self._reader_tools = QToolBar(self.tr("阅读"), self)
        self._reader_tools.setObjectName("readerToolbar")
        self._reader_tools.setMovable(False)
        self.addToolBar(self._reader_tools)
        self._previous = self._reader_tools.addAction(self.tr("上一页"))
        self._previous.triggered.connect(self._previous_page)
        self._page = QSpinBox()
        self._page.setObjectName("readerPageNumber")
        self._page.setAccessibleName(self.tr("页码"))
        self._page.setKeyboardTracking(False)
        self._page.setMinimum(1)
        self._page.valueChanged.connect(self._jump_to_page)
        self._reader_tools.addWidget(self._page)
        self._next = self._reader_tools.addAction(self.tr("下一页"))
        self._next.triggered.connect(self._next_page)
        self._reader_tools.addSeparator()

        zoom_out = self._reader_tools.addAction(self.tr("缩小"))
        zoom_out.setShortcut(QKeySequence(QKeySequence.StandardKey.ZoomOut))
        zoom_out.triggered.connect(self._zoom_out)
        self._zoom = QSpinBox()
        self._zoom.setObjectName("readerZoom")
        self._zoom.setAccessibleName(self.tr("缩放比例"))
        self._zoom.setRange(10, 800)
        self._zoom.setSuffix(" %")
        self._zoom.setSingleStep(10)
        self._zoom.setValue(100)
        self._zoom.setKeyboardTracking(False)
        self._zoom.valueChanged.connect(self._apply_zoom)
        self._reader_tools.addWidget(self._zoom)
        zoom_in = self._reader_tools.addAction(self.tr("放大"))
        zoom_in.setShortcut(QKeySequence(QKeySequence.StandardKey.ZoomIn))
        zoom_in.triggered.connect(self._zoom_in)
        self._reader_tools.addSeparator()
        self._reader_tools.addAction(self.tr("适合宽度"), self.view.fit_width)
        self._reader_tools.addAction(self.tr("适合页面"), self.view.fit_page)
        self._reader_tools.addSeparator()
        self._toggle_thumbnails = self._reader_tools.addAction(self.tr("缩略图"))
        self._toggle_thumbnails.setCheckable(True)
        self._toggle_thumbnails.setChecked(True)
        self._toggle_thumbnails.toggled.connect(self._sync_thumbnail_visibility)
        self._edit_mode_action = self._reader_tools.addAction(self.tr("编辑"))
        self._edit_mode_action.setObjectName("editModeAction")
        self._edit_mode_action.setCheckable(True)
        self._edit_mode_action.toggled.connect(self.view.set_edit_mode)
        self._add_text_action = self._reader_tools.addAction(self.tr("新增文本框"))
        self._add_text_action.setObjectName("addTextAction")
        self._add_text_action.setCheckable(True)
        self._add_text_action.setEnabled(False)
        self._add_text_action.toggled.connect(self.text_editing.set_add_text_armed)
        self.text_editing.add_text_armed_changed.connect(self._add_text_action.setChecked)
        self._reader_tools.addAction(self._insert_image_action)

        page_menu = self.menuBar().addMenu(self.tr("页面"))
        self._rotate_left_action = page_menu.addAction(self.tr("向左旋转"), self._rotate_left)
        self._rotate_left_action.setObjectName("rotatePagesLeftAction")
        self._rotate_right_action = page_menu.addAction(self.tr("向右旋转"), self._rotate_right)
        self._rotate_right_action.setObjectName("rotatePagesRightAction")
        self._delete_pages_action = page_menu.addAction(self.tr("删除页面"), self._delete_pages)
        self._delete_pages_action.setObjectName("deletePagesAction")
        page_menu.addSeparator()
        self._insert_blank_action = page_menu.addAction(self.tr("插入空白页"), self._insert_blank)
        self._insert_blank_action.setObjectName("insertBlankPageAction")
        self._insert_pdf_action = page_menu.addAction(self.tr("插入 PDF 页面…"), self._insert_pdf)
        self._insert_pdf_action.setObjectName("insertPdfPagesAction")
        self._extract_pages_action = page_menu.addAction(self.tr("提取页面…"), self._extract_pages)
        self._extract_pages_action.setObjectName("extractPagesAction")
        self._extract_remove_action = page_menu.addAction(
            self.tr("提取并删除所选页…"), self._extract_and_remove_pages
        )
        self._extract_remove_action.setObjectName("extractAndRemovePagesAction")

        tools_menu = self.menuBar().addMenu(self.tr("工具"))
        tools_action = tools_menu.addAction(self.tr("工具中心…"), self._open_tool_center)
        tools_action.setObjectName("toolCenterAction")
        help_menu = self.menuBar().addMenu(self.tr("帮助"))
        help_menu.setObjectName("helpMenu")
        guide_action = help_menu.addAction(self.tr("用户指南"), self._open_user_guide)
        guide_action.setObjectName("userGuideAction")
        guide_action.setShortcut(QKeySequence(QKeySequence.StandardKey.HelpContents))
        about_action = help_menu.addAction(self.tr("关于 FRPDF"), self._open_about)
        about_action.setObjectName("aboutAction")

        self._page_tools = QToolBar(self.tr("页面操作"), self)
        self._page_tools.setObjectName("pageToolbar")
        self._page_tools.setMovable(False)
        self.addToolBar(self._page_tools)
        for action in (
            self._rotate_left_action,
            self._rotate_right_action,
            self._delete_pages_action,
            self._insert_blank_action,
            self._insert_pdf_action,
            self._extract_pages_action,
        ):
            self._page_tools.addAction(action)
            self._thumbnails.addAction(action)
        self._thumbnails.addAction(self._extract_remove_action)
        self._thumbnails.setContextMenuPolicy(Qt.ContextMenuPolicy.ActionsContextMenu)
        self._thumbnails.selectionModel().selectionChanged.connect(self._sync_page_actions)
        self._page_tools.hide()
        self._sync_page_actions()

        self._find = FindToolbar(self.view)
        self.addToolBarBreak(Qt.ToolBarArea.TopToolBarArea)
        self.addToolBar(self._find)
        self._text_tools = TextFormatToolbar(self.view, self)
        self.addToolBar(self._text_tools)
        self.text_editing.draft_changed.connect(self._text_tools.set_editor)
        self.text_editing.draft_changed.connect(self._sync_history_actions)
        self.text_editing.document_changed.connect(self._refresh_text_page)
        self._text_tools.status_message.connect(self._show_text_status)
        self._find_action = self._reader_tools.addAction(self.tr("查找"), self._find.open_find)
        self._find_action.setObjectName("findAction")
        self._find_action.setShortcut(QKeySequence(QKeySequence.StandardKey.Find))
        self._find_action.setEnabled(False)
        self._reader_tools.setEnabled(False)
        self.view.page_changed.connect(self._sync_page)
        self.view.zoom_changed.connect(self._sync_zoom)
        self.view.render_failed.connect(self._show_render_failure)

    def _open_tool_center(self) -> None:
        if self._tool_center is None:
            self._tool_center = ToolCenter(
                self,
                compression_preset=self._preferences.compression_preset,
                output_directory=self._preferences.save_directory,
            )
        self._tool_center.show()
        self._tool_center.raise_()
        self._tool_center.activateWindow()

    def _open_about(self) -> None:
        AboutDialog(self).open()

    def _open_user_guide(self) -> None:
        UserGuideDialog(self).open()

    def _open_preferences(self) -> None:
        PreferencesDialog(self._preferences, self._apply_preferences, self).open()

    def _apply_preferences(self, preferences: Preferences) -> bool:
        if preferences == self._preferences:
            return True
        if not write_preferences(self._settings, preferences):
            logger.warning("无法写入应用设置 %r", self._settings.fileName())
            return False
        previous = self._preferences
        self._preferences = preferences
        if preferences.theme != previous.theme:
            apply_theme(preferences.theme)
        self.view.set_render_quality(preferences.render_quality)
        self.object_editing.set_output_directory(preferences.save_directory)
        if self._tool_center is not None:
            self._tool_center.set_defaults(
                compression_preset=preferences.compression_preset,
                output_directory=preferences.save_directory,
            )
        return True

    @property
    def document(self) -> PdfDocument | None:
        """Return the currently displayed document."""
        return self._document

    def set_document(self, document: PdfDocument | None) -> None:
        """Transfer an open document into the window and release the previous one."""
        previous = self._document
        if document is previous:
            return
        self._edit_mode_action.setChecked(False)
        self.view.set_document(document)
        self._document = document
        self._find.set_document(document)
        self._content.setCurrentWidget(self.view if document is not None else self._empty)
        self._thumbnails.set_document(document)
        self._sync_thumbnail_visibility(self._toggle_thumbnails.isChecked())
        if previous is not None:
            previous.close()

        count = document.page_count if document is not None else 0
        with QSignalBlocker(self._page):
            self._page.setMaximum(max(1, count))
            self._page.setSuffix(f" / {count}" if document is not None else "")
        self._reader_tools.setEnabled(document is not None)
        self._find_action.setEnabled(document is not None)
        self._page_tools.setVisible(document is not None)
        self._sync_page(self.view.page_index)
        self._sync_zoom(self.view.zoom)
        self._sync_document_status()
        self._sync_history_actions()
        self._sync_page_actions()

    def refresh_document_views(self, page_index: int | None = None) -> None:
        """Refresh page rasters, page controls and thumbnails after a document change."""
        document = self._document
        if document is None:
            return
        target = self.view.page_index if page_index is None else page_index
        self._find.set_document(document)
        self._thumbnails.set_document(document)
        self.view.set_document(document, refresh=True)
        with QSignalBlocker(self._page):
            self._page.setMaximum(document.page_count)
            self._page.setSuffix(f" / {document.page_count}")
        self.view.goto_page(target)
        self._sync_page(self.view.page_index)
        self._sync_document_status()
        self._sync_history_actions()
        self._sync_page_actions()

    def _refresh_text_page(self, page_index: int) -> None:
        self.view.refresh_page(page_index)
        self._find.set_document(self._document)
        self._thumbnails.set_document(self._document)
        self._thumbnails.set_current_page(self.view.page_index)
        self._sync_document_status()
        self._sync_history_actions()

    def _refresh_object_pages(self, indexes: tuple[int, ...]) -> None:
        if indexes:
            self._refresh_text_page(indexes[0])
            for index in indexes[1:]:
                self.view.refresh_page(index)

    def _show_object_properties(self, selected: PageObject | None) -> None:
        if selected is not None:
            self.text_block_tools.clear()
        self.object_properties.set_object(selected)
        self._object_dock.setVisible(selected is not None)

    def _choose_page_image(self) -> None:
        if self.object_editing.choose_insertion():
            self.text_block_tools.clear()
            self._edit_mode_action.setChecked(True)

    def open_path(self, path: Path | str) -> bool:
        """Open a selected PDF, leaving the current one available on failure or cancellation."""
        path = Path(abspath(path))
        try:
            try:
                document = PdfDocument.open(path)
            except PdfPasswordRequired:
                document = self._unlock_pdf(path)
        except PdfOpenError as exc:
            QMessageBox.warning(self, self.tr("无法打开 PDF"), str(exc))
            return False
        if document is None:
            return False
        if not self._confirm_document_close():
            document.close()
            return False
        try:
            self.set_document(document)
        except (RuntimeError, ValueError) as exc:
            document.close()
            QMessageBox.warning(self, self.tr("无法显示 PDF"), str(exc))
            return False
        self._remember_recent(path)
        self.view.setFocus()
        logger.info("已打开 PDF %r，%d 页", path.name, document.page_count)
        return True

    def _unlock_pdf(self, path: Path) -> PdfDocument | None:
        title = self.tr("打开受密码保护的 PDF")
        prompt = self.tr("请输入打开密码")
        while True:
            password, accepted = QInputDialog.getText(
                self, title, prompt, QLineEdit.EchoMode.Password
            )
            if not accepted:
                return None
            try:
                return PdfDocument.open(path, password)
            except PdfInvalidPassword:
                prompt = self.tr("密码不正确，请重试")

    def _choose_file(self) -> None:
        folder = str(self._document.path.parent) if self._document and self._document.path else ""
        path, _ = QFileDialog.getOpenFileName(
            self, self.tr("打开 PDF"), folder, self.tr("PDF 文件 (*.pdf)")
        )
        if path:
            self.open_path(path)

    def _choose_output(self, caption: str, suggested: str) -> Path | None:
        path = Path(suggested)
        directory = available_directory(self._preferences.save_directory)
        if directory is not None:
            path = directory / path.name
        elif not path.is_absolute() and self._document is not None and self._document.path:
            path = self._document.path.parent / path
        value, _ = QFileDialog.getSaveFileName(
            self, caption, str(path), self.tr("PDF 文件 (*.pdf)")
        )
        if not value:
            return None
        path = Path(value)
        return path if path.suffix.casefold() == ".pdf" else path.with_name(path.name + ".pdf")

    def _save_document(self) -> bool:
        document = self._document
        if document is None:
            return False
        if document.path is None:
            return self._save_document_as()
        return self._save_to(document.path)

    def _save_document_as(self) -> bool:
        document = self._document
        if document is None:
            return False
        suggested = str(document.path) if document.path else self.tr("未命名.pdf")
        target = self._choose_output(self.tr("另存为 PDF"), suggested)
        return self._save_to(target) if target is not None else False

    def _save_to(self, target: Path) -> bool:
        document = self._document
        if (
            document is None
            or not self.text_editing.authorize_edit()
            or not self.text_editing.commit()
        ):
            return False
        choice = self._choose_encryption() if document.is_encrypted else None
        if document.is_encrypted and choice is None:
            return False
        try:
            path = save_document(document, target, SaveOptions(encryption=choice))
        except PdfSaveError as error:
            QMessageBox.warning(self, self.tr("保存失败"), str(error))
            return False
        self._remember_recent(path)
        self._sync_document_status()
        self._sync_history_actions()
        self.statusBar().showMessage(self.tr("已保存"), 5000)
        return True

    def _choose_encryption(self) -> EncryptionChoice | None:
        dialog = QMessageBox(
            QMessageBox.Icon.Question,
            self.tr("保存加密 PDF"),
            self.tr("是否保留原有密码保护？"),
            parent=self,
        )
        keep = dialog.addButton(self.tr("保留加密"), QMessageBox.ButtonRole.AcceptRole)
        remove = dialog.addButton(self.tr("移除加密"), QMessageBox.ButtonRole.DestructiveRole)
        cancel = dialog.addButton(self.tr("取消"), QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(keep)
        dialog.setEscapeButton(cancel)
        dialog.exec()
        if dialog.clickedButton() is keep:
            return EncryptionChoice.KEEP
        if dialog.clickedButton() is remove:
            return EncryptionChoice.REMOVE
        return None

    def _export_document(self) -> None:
        document = self._document
        if document is None:
            return
        filename = f"{document.path.stem} - 导出.pdf" if document.path else self.tr("导出.pdf")
        target = self._choose_output(self.tr("导出 PDF"), filename)
        if target is None:
            return
        dialog = ExportOptionsDialog(document.is_encrypted, self)
        if (
            dialog.exec() != QDialog.DialogCode.Accepted
            or not self.text_editing.authorize_edit()
            or not self.text_editing.commit()
        ):
            return
        try:
            export_pdf(document, target, dialog.options())
        except PdfSaveError as error:
            QMessageBox.warning(self, self.tr("导出失败"), str(error))
            return
        self.statusBar().showMessage(self.tr("已导出 PDF"), 5000)

    def _recent_paths(self) -> list[str]:
        return self._settings.value("recentFiles", [], type=list)

    def _remember_recent(self, path: Path) -> None:
        path_text = str(path)
        key = normcase(path_text)
        previous = [entry for entry in self._recent_paths() if normcase(normpath(entry)) != key]
        self._settings.setValue("recentFiles", [path_text, *previous][:12])
        self._refresh_recent_menu()

    def _refresh_recent_menu(self) -> None:
        entries = self._recent_paths()
        self._recent_menu.clear()
        self._recent_menu.setEnabled(bool(entries))
        for path in entries:
            label = Path(path).name.replace("&", "&&")
            action = self._recent_menu.addAction(label)
            action.setToolTip(path)
            action.setData(path)
            action.triggered.connect(lambda _checked=False, target=path: self.open_path(target))

    def _sync_document_status(self) -> None:
        document = self._document
        name = document.path.name if document is not None and document.path is not None else ""
        title = self.tr("{name} — FRPDF").format(name=name) if name else "FRPDF"
        if document is not None and document.is_dirty:
            title = f"{title} *"
        self.setWindowTitle(title)
        self.setWindowFilePath(str(document.path) if document and document.path else "")
        messages: list[str] = []
        if document is not None:
            if document.is_read_only:
                messages.append(self.tr("只读 · 文件限制修改"))
            if document.is_repaired:
                messages.append(self.tr("已修复文件结构"))
        self._document_status.setText("  |  ".join(messages))
        self._document_status.setVisible(bool(messages))

    def _sync_history_actions(self) -> None:
        document = self._document
        drafting = self.text_editing.editor is not None
        self._undo_action.setEnabled(not drafting and document is not None and document.can_undo)
        self._redo_action.setEnabled(not drafting and document is not None and document.can_redo)
        editable = document is not None and not document.is_read_only
        self._add_text_action.setEnabled(editable)
        self._insert_image_action.setEnabled(editable)
        self._background_objects_action.setEnabled(document is not None)
        self._save_action.setEnabled(editable)
        self._save_as_action.setEnabled(editable)
        self._export_action.setEnabled(editable)

    def _undo(self) -> None:
        self._step_history(redo=False)

    def _redo(self) -> None:
        self._step_history(redo=True)

    def _step_history(self, *, redo: bool) -> None:
        document = self._document
        if document is None:
            return
        try:
            applied = document.redo() if redo else document.undo()
        except RuntimeError as exc:
            QMessageBox.warning(self, self.tr("无法恢复文档状态"), str(exc))
            return
        if applied:
            self.refresh_document_views()

    def _selected_pages(self) -> tuple[int, ...]:
        selected = self._thumbnails.selected_pages()
        if selected:
            return selected
        index = self.view.page_index
        return (index,) if index >= 0 else ()

    def _sync_page_actions(self) -> None:
        document = self._document
        editable = document is not None and not document.is_read_only
        self._rotate_left_action.setEnabled(editable)
        self._rotate_right_action.setEnabled(editable)
        self._insert_blank_action.setEnabled(editable)
        self._insert_pdf_action.setEnabled(editable)
        can_remove = (
            editable and document is not None and len(self._selected_pages()) < document.page_count
        )
        self._delete_pages_action.setEnabled(can_remove)
        self._extract_remove_action.setEnabled(can_remove)
        self._extract_pages_action.setEnabled(document is not None)
        self._thumbnails.set_reorder_enabled(
            editable and document is not None and document.page_count > 1
        )

    def _edit_pages(
        self, edit: Callable[[PdfDocument], bool], page_index: int | None = None
    ) -> None:
        document = self._document
        if (
            document is None
            or not self.text_editing.authorize_edit()
            or not self.text_editing.commit()
        ):
            return
        try:
            changed = edit(document)
        except (OSError, RuntimeError, ValueError, IndexError) as error:
            QMessageBox.warning(self, self.tr("无法修改页面"), str(error))
            return
        if changed:
            self.refresh_document_views(page_index)

    def _rotate_left(self) -> None:
        self._edit_pages(lambda document: pages.rotate(document, self._selected_pages(), -90))

    def _rotate_right(self) -> None:
        self._edit_pages(lambda document: pages.rotate(document, self._selected_pages(), 90))

    def _delete_pages(self) -> None:
        selection = self._selected_pages()
        if selection:
            self._edit_pages(lambda document: pages.delete(document, selection), selection[0])

    def _move_pages(self, indexes: tuple[int, ...], boundary: int) -> None:
        target = boundary - sum(index < boundary for index in indexes)
        self._edit_pages(lambda document: pages.move(document, indexes, boundary), target)

    def _insert_blank(self) -> None:
        document = self._document
        if document is None:
            return
        current = self.view.page_index
        width, height = document.page_size(current)
        self._edit_pages(
            lambda editable: pages.insert_blank(editable, current + 1, width, height), current + 1
        )

    def _insert_pdf(self) -> None:
        if self._document is None:
            return
        path, _ = QFileDialog.getOpenFileName(
            self, self.tr("插入 PDF 页面"), "", self.tr("PDF 文件 (*.pdf)")
        )
        if not path:
            return
        try:
            try:
                source = PdfDocument.open(path)
            except PdfPasswordRequired:
                source = self._unlock_pdf(Path(path))
        except PdfOpenError as error:
            QMessageBox.warning(self, self.tr("无法打开插页来源"), str(error))
            return
        if source is None:
            return
        with source:
            selection = self._pages_to_insert(source.page_count)
            if selection is not None:
                boundary = self.view.page_index + 1
                self._edit_pages(
                    lambda document: pages.insert_from(document, source, boundary, selection),
                    boundary,
                )

    def _pages_to_insert(self, count: int) -> tuple[int, ...] | None:
        if count == 1:
            return (0,)
        text = f"1-{count}"
        while True:
            text, accepted = QInputDialog.getText(
                self, self.tr("选择要插入的页"), self.tr("页码范围，如 1-3,5"), text=text
            )
            if not accepted:
                return None
            try:
                return parse_page_ranges(text, count)
            except ValueError as error:
                QMessageBox.warning(self, self.tr("页码范围无效"), str(error))

    def _extract_and_remove_pages(self) -> None:
        self._extract_pages(remove=True)

    def _extract_pages(self, *, remove: bool = False) -> None:
        document = self._document
        selected = self._selected_pages()
        if document is None or not selected or not self.text_editing.commit():
            return
        if remove and (document.is_read_only or len(selected) >= document.page_count):
            QMessageBox.warning(
                self, self.tr("无法删除所选页"), self.tr("请使用可编辑文档并至少保留一页")
            )
            return
        revision = document.revision(0)
        suggested = f"{document.path.stem} - 提取.pdf" if document.path else self.tr("提取页面.pdf")
        title = self.tr("提取并删除所选页") if remove else self.tr("提取所选页面")
        output = self._choose_output(title, suggested)
        if output is None:
            return
        if document is not self._document or document.is_closed or revision != document.revision(0):
            QMessageBox.warning(
                self, self.tr("无法提取页面"), self.tr("文档已变化，请重新选择页面")
            )
            return
        if remove and not self.text_editing.authorize_edit():
            return
        try:
            pages.extract(document, selected, output)
        except (OSError, RuntimeError, ValueError, IndexError) as error:
            QMessageBox.warning(self, self.tr("无法提取页面"), str(error))
            return
        self.statusBar().showMessage(self.tr("已提取 {pages} 页").format(pages=len(selected)), 5000)
        if remove:
            self._edit_pages(lambda editable: pages.delete(editable, selected), selected[0])

    def _confirm_document_close(self) -> bool:
        document = self._document
        editor = self.text_editing.editor
        drafting = editor is not None and (editor.document().isModified() or editor.composing)
        if document is None or not (document.is_dirty or drafting):
            return True
        dialog = QMessageBox(
            QMessageBox.Icon.Warning,
            self.tr("有未保存的更改"),
            self.tr("关闭当前文档会丢失未保存的更改。"),
            parent=self,
        )
        save = dialog.addButton(self.tr("保存"), QMessageBox.ButtonRole.AcceptRole)
        discard = dialog.addButton(self.tr("放弃更改"), QMessageBox.ButtonRole.DestructiveRole)
        cancel = dialog.addButton(self.tr("取消"), QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(cancel)
        dialog.setEscapeButton(cancel)
        dialog.exec()
        if dialog.clickedButton() is save:
            return self._save_document()
        return dialog.clickedButton() is discard

    @staticmethod
    def _drop_path(event: QDragEnterEvent | QDropEvent) -> Path | None:
        urls = event.mimeData().urls()
        if len(urls) != 1 or not urls[0].isLocalFile():
            return None
        path = Path(urls[0].toLocalFile())
        if (
            path.suffix.casefold() != ".pdf"
            or not event.possibleActions() & Qt.DropAction.CopyAction
        ):
            return None
        return path

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if self._drop_path(event) is None:
            event.ignore()
            return
        event.setDropAction(Qt.DropAction.CopyAction)
        event.accept()

    def dropEvent(self, event: QDropEvent) -> None:
        path = self._drop_path(event)
        if path is None or not self.open_path(path):
            event.ignore()
            return
        event.setDropAction(Qt.DropAction.CopyAction)
        event.accept()

    def _jump_to_page(self, number: int) -> None:
        if self._document is not None:
            self.view.goto_page(number - 1)

    def _previous_page(self) -> None:
        self.view.goto_page(self.view.page_index - 1)

    def _next_page(self) -> None:
        self.view.goto_page(self.view.page_index + 1)

    def _sync_page(self, index: int) -> None:
        self._thumbnails.set_current_page(index)
        with QSignalBlocker(self._page):
            self._page.setValue(index + 1)
        count = self._document.page_count if self._document is not None else 0
        self._previous.setEnabled(index > 0)
        self._next.setEnabled(index + 1 < count)

    def _sync_thumbnail_visibility(self, visible: bool) -> None:
        self._thumbnail_dock.setVisible(visible and self._document is not None)

    def _apply_zoom(self, percent: int) -> None:
        self.view.set_zoom(percent / 100)

    def _zoom_in(self) -> None:
        self.view.set_zoom(self.view.zoom * 1.25)

    def _zoom_out(self) -> None:
        self.view.set_zoom(self.view.zoom / 1.25)

    def _sync_zoom(self, zoom: float) -> None:
        with QSignalBlocker(self._zoom):
            self._zoom.setValue(round(zoom * 100))

    def _show_render_failure(self, index: int, message: str) -> None:
        self.statusBar().showMessage(
            self.tr("第 {page} 页{message}").format(page=index + 1, message=message), 5000
        )

    def _show_text_status(self, message: str) -> None:
        self.statusBar().showMessage(message, 6500)

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self._confirm_document_close():
            event.ignore()
            return
        if self._tool_center is not None and not self._tool_center.close():
            event.ignore()
            return
        self.set_document(None)
        super().closeEvent(event)
