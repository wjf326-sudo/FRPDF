"""Controls for the current text draft's character and paragraph properties."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtGui import QAction, QColor, QFontDatabase
from PySide6.QtWidgets import QColorDialog, QComboBox, QDoubleSpinBox, QLabel, QToolBar, QWidget

from frpdf.core.text_edit import TextEditError
from frpdf.core.text_model import Align
from frpdf.ui.editor.text_block_editor import TextBlockEditor


class TextFormatToolbar(QToolBar):
    """Edit a selection, or the whole text box when nothing is selected."""

    status_message = Signal(str)

    def __init__(self, target: QWidget, parent: QWidget) -> None:
        super().__init__(parent)
        self._target = target
        self.setWindowTitle(self.tr("文字格式"))
        self.setObjectName("textFormatToolbar")
        self.setMovable(False)
        self._editor: TextBlockEditor | None = None
        self._font = QComboBox()
        self._font.setObjectName("textFontFamily")
        self._font.setAccessibleName(self.tr("字体"))
        self._font.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self._font.setMinimumContentsLength(13)
        self._font.addItem(self.tr("原字体"), "")
        for family in QFontDatabase.families():
            if not family.startswith("FRPDF-"):
                self._font.addItem(family, family)
        self._font.activated.connect(self._change_family)
        self.addWidget(self._font)
        self._size = self._number("textFontSize", self.tr("字号"))
        self._size.valueChanged.connect(self._change_size)
        self._color = self.addAction(self.tr("颜色"), self._choose_color)
        self._color.setObjectName("textFontColor")
        self._styles: dict[str, QAction] = {}
        for field, label in (
            ("bold", self.tr("加粗")),
            ("italic", self.tr("斜体")),
            ("underline", self.tr("下划线")),
            ("strike", self.tr("删除线")),
        ):
            action = self.addAction(label)
            action.setObjectName(f"textStyle{field.title()}")
            action.setCheckable(True)
            action.triggered.connect(lambda checked, key=field: self._apply(**{key: checked}))
            self._styles[field] = action
        self.addSeparator()
        self._align = QComboBox()
        self._align.setObjectName("textAlignment")
        self._align.setAccessibleName(self.tr("对齐"))
        for align, label in (
            (Align.LEFT, self.tr("左对齐")),
            (Align.CENTER, self.tr("居中")),
            (Align.RIGHT, self.tr("右对齐")),
            (Align.JUSTIFY, self.tr("两端对齐")),
        ):
            self._align.addItem(label, align.value)
        self._align.activated.connect(self._change_alignment)
        self.addWidget(self._align)
        self._pitch = self._number("textLinePitch", self.tr("行距"))
        self._pitch.valueChanged.connect(self._change_pitch)
        self._fit = self.addAction(self.tr("缩小字号以适应"), self._shrink)
        self._fit.setObjectName("fitTextFrameAction")
        self._fit.setVisible(False)
        self._face = QLabel()
        self._face.setObjectName("textActualFont")
        self.addWidget(self._face)
        self.hide()

    def _number(self, name: str, label: str) -> QDoubleSpinBox:
        self.addWidget(QLabel(label))
        control = QDoubleSpinBox()
        control.setObjectName(name)
        control.setAccessibleName(label)
        control.setRange(1, 999)
        control.setDecimals(2)
        control.setKeyboardTracking(False)
        self.addWidget(control)
        return control

    def set_editor(self, editor: TextBlockEditor | None) -> None:
        """Bind the formatting controls to the active draft."""
        if self._editor is not None:
            self._editor.format_changed.disconnect(self._sync)
        self._editor = editor
        if editor is not None:
            editor.format_changed.connect(self._sync)
            self._sync()
        self.setVisible(editor is not None)

    def _sync(self) -> None:
        if self._editor is None:
            return
        state = self._editor.format_state()
        with QSignalBlocker(self._font):
            self._font.setCurrentIndex(max(0, self._font.findData(state.family)))
        with QSignalBlocker(self._size):
            self._size.setValue(state.size)
        with QSignalBlocker(self._align):
            self._align.setCurrentIndex(self._align.findData(state.align.value))
        with QSignalBlocker(self._pitch):
            self._pitch.setValue(state.line_pitch)
        self._color.setToolTip(
            self.tr("文字颜色 {color}").format(color=QColor.fromRgb(state.color).name())
        )
        for field, action in self._styles.items():
            action.setChecked(getattr(state, field))
        self._fit.setVisible(
            self._editor.document().isModified()
            and not self._editor.composing
            and not self._editor.fits_frame()
        )
        self._face.setText(self.tr("实际字体：{font}").format(font=state.face_name))

    def _shrink(self) -> None:
        if self._editor is None:
            return
        try:
            if not self._editor.shrink_to_frame():
                self.status_message.emit(self.tr("文字仍超出原区域。请缩短文字或调整文本框。"))
        except TextEditError as error:
            self.status_message.emit(str(error))
        finally:
            self._sync()
            self._target.setFocus(Qt.FocusReason.OtherFocusReason)
            self._editor.setFocus(Qt.FocusReason.OtherFocusReason)

    def _apply(self, **properties: Any) -> None:
        if self._editor is None:
            return
        try:
            self._editor.apply_format(**properties)
        except TextEditError as error:
            self.status_message.emit(str(error))
        finally:
            self._sync()
            self._target.setFocus(Qt.FocusReason.OtherFocusReason)
            self._editor.setFocus(Qt.FocusReason.OtherFocusReason)

    def _change_family(self, index: int) -> None:
        self._apply(family=self._font.itemData(index))

    def _change_size(self, size: float) -> None:
        self._apply(size=size)

    def _change_alignment(self, index: int) -> None:
        self._apply(align=Align(self._align.itemData(index)))

    def _change_pitch(self, pitch: float) -> None:
        self._apply(line_pitch=pitch)

    def _choose_color(self) -> None:
        if self._editor is not None:
            color = QColorDialog.getColor(QColor.fromRgb(self._editor.format_state().color), self)
            if color.isValid():
                self._apply(color=color.rgb() & 0xFFFFFF)
