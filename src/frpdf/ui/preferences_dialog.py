"""Edit output defaults, rendering and the application theme."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from frpdf.ui.preferences import Preferences, available_directory


class PreferencesDialog(QDialog):
    """Apply verified settings when the user confirms the dialog."""

    def __init__(
        self,
        preferences: Preferences,
        apply: Callable[[Preferences], bool],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._initial = preferences
        self._apply = apply
        self.setObjectName("preferencesDialog")
        self.setWindowTitle(self.tr("设置"))
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(520, 0)

        layout = QVBoxLayout(self)
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        layout.addLayout(form)
        directory_row = QHBoxLayout()
        self._directory = QLineEdit(str(preferences.save_directory or ""))
        self._directory.setObjectName("defaultSaveDirectory")
        self._directory.setClearButtonEnabled(True)
        self._directory.setPlaceholderText(self.tr("使用源文件所在的文件夹"))
        label = QLabel(self.tr("默认保存位置"))
        label.setBuddy(self._directory)
        directory_row.addWidget(self._directory, 1)
        browse = QPushButton(self.tr("浏览…"))
        browse.setObjectName("browseSaveDirectory")
        browse.clicked.connect(self._choose_directory)
        directory_row.addWidget(browse)
        form.addRow(label, directory_row)

        self._compression = self._combo(
            "defaultCompressionPreset",
            (
                (self.tr("推荐"), "recommended"),
                (self.tr("无损"), "lossless"),
                (self.tr("强力"), "strong"),
            ),
            preferences.compression_preset,
        )
        form.addRow(self.tr("默认压缩预设"), self._compression)
        self._render_quality = self._combo(
            "renderQuality",
            (
                (self.tr("流畅"), "performance"),
                (self.tr("均衡"), "balanced"),
                (self.tr("清晰"), "high"),
            ),
            preferences.render_quality,
        )
        form.addRow(self.tr("渲染质量"), self._render_quality)
        self._theme = self._combo(
            "interfaceTheme",
            (
                (self.tr("跟随系统"), "system"),
                (self.tr("浅色"), "light"),
                (self.tr("深色"), "dark"),
            ),
            preferences.theme,
        )
        form.addRow(self.tr("界面主题"), self._theme)

        self._error = QLabel()
        self._error.setObjectName("preferencesError")
        self._error.setWordWrap(True)
        self._error.hide()
        self._directory.textChanged.connect(self._error.hide)
        layout.addWidget(self._error)

        buttons = QDialogButtonBox()
        confirm = buttons.addButton(self.tr("确定"), QDialogButtonBox.ButtonRole.AcceptRole)
        confirm.setObjectName("applyPreferences")
        confirm.setDefault(True)
        cancel = buttons.addButton(self.tr("取消"), QDialogButtonBox.ButtonRole.RejectRole)
        cancel.setObjectName("cancelPreferences")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _combo(self, name: str, items: tuple[tuple[str, str], ...], selected: str) -> QComboBox:
        widget = QComboBox()
        widget.setObjectName(name)
        for label, value in items:
            widget.addItem(label, value)
        widget.setCurrentIndex(max(0, widget.findData(selected)))
        return widget

    def _typed_directory(self) -> Path | None:
        text = self._directory.text().strip()
        return Path(text) if text else None

    def _choose_directory(self) -> None:
        directory = available_directory(self._typed_directory())
        path = QFileDialog.getExistingDirectory(
            self, self.tr("选择默认保存位置"), str(directory or "")
        )
        if path:
            self._directory.setText(path)

    def accept(self) -> None:
        directory = self._typed_directory()
        if (
            directory is not None
            and directory != self._initial.save_directory
            and available_directory(directory) is None
        ):
            self._error.setText(self.tr("请选择一个现有的文件夹，或清空默认保存位置。"))
            self._error.show()
            self._directory.setFocus()
            return

        preferences = Preferences(
            save_directory=directory,
            compression_preset=self._compression.currentData(),
            render_quality=self._render_quality.currentData(),
            theme=self._theme.currentData(),
        )
        if not self._apply(preferences):
            self._error.setText(self.tr("无法保存设置。请检查设置文件的写入权限。"))
            self._error.show()
            return
        super().accept()
