"""Geometry controls and local file dialogs for the page object editor."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QIODevice, QSaveFile, Qt, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QMessageBox,
    QPushButton,
    QWidget,
)

from frpdf.core.geometry import Rect
from frpdf.core.objects import ExtractedImage, ImageFit, PageObject
from frpdf.ui.preferences import available_directory


class _PointField(QDoubleSpinBox):
    apply_requested = Signal()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            event.accept()
            self.apply_requested.emit()
        else:
            super().keyPressEvent(event)


class ObjectProperties(QWidget):
    """Submit one display-space rectangle for the current object."""

    bounds_requested = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("objectProperties")
        self._initial: Rect | None = None
        self._baseline: tuple[float, ...] = ()
        self._fields: list[_PointField] = []
        layout = QFormLayout(self)
        for name, label, minimum in (
            ("objectX", self.tr("X"), -1_000_000_000.0),
            ("objectY", self.tr("Y"), -1_000_000_000.0),
            ("objectWidth", self.tr("宽度"), 0.001),
            ("objectHeight", self.tr("高度"), 0.001),
        ):
            field = _PointField(self)
            field.setObjectName(name)
            field.setAccessibleName(label)
            field.setSuffix(self.tr(" pt"))
            field.setDecimals(3)
            field.setRange(minimum, 1_000_000_000.0)
            field.valueChanged.connect(self._refresh_apply)
            field.apply_requested.connect(self._apply)
            self._fields.append(field)
            layout.addRow(label, field)

        self._apply_button = QPushButton(self.tr("应用"), self)
        self._apply_button.setObjectName("applyObjectGeometry")
        self._apply_button.clicked.connect(self._apply)
        layout.addRow(self._apply_button)
        self.setEnabled(False)

    def set_object(self, obj: PageObject | None) -> None:
        """Refresh the controls from a selected object without submitting an edit."""
        self._initial = None
        if obj is not None:
            x0, y0, x1, y1 = obj.bbox
            self._initial = (x0, y0, x1 - x0, y1 - y0)
        for field, value in zip(self._fields, self._initial or (0, 0, 0, 0), strict=True):
            field.setValue(value)
        self._baseline = self._values()
        self.setEnabled(obj is not None and obj.editable)
        self._refresh_apply()

    def _values(self) -> tuple[float, ...]:
        return tuple(field.value() for field in self._fields)

    def _refresh_apply(self) -> None:
        self._apply_button.setEnabled(self.isEnabled() and self._values() != self._baseline)

    def _apply(self) -> None:
        if self._initial is None or not self.isEnabled():
            return
        for field in self._fields:
            field.interpretText()
        values = self._values()
        if values == self._baseline:
            return
        # Retain the precision of fields the user didn't edit.
        x, y, width, height = (
            initial if current == display else current
            for initial, current, display in zip(self._initial, values, self._baseline, strict=True)
        )
        self.bounds_requested.emit((x, y, x + width, y + height))


@dataclass(frozen=True, slots=True)
class ImageChoice:
    """Raster bytes plus the chosen replacement fit and scope."""

    data: bytes
    fit: ImageFit
    shared: bool


class _ReplacementDialog(QDialog):
    def __init__(self, parent: QWidget, *, shared: bool, can_replace_all: bool) -> None:
        super().__init__(parent)
        self.setObjectName("imageReplacementOptions")
        self.setWindowTitle(self.tr("替换图片"))
        layout = QFormLayout(self)
        self.fit = QComboBox(self)
        self.fit.setObjectName("imageFit")
        self.fit.addItem(self.tr("适应（保持比例）"), "fit")
        self.fit.addItem(self.tr("填充（裁剪溢出部分）"), "fill")
        self.fit.addItem(self.tr("拉伸（铺满选区）"), "stretch")
        layout.addRow(self.tr("尺寸"), self.fit)

        self.scope = QComboBox(self)
        self.scope.setObjectName("imageReplaceScope")
        self.scope.addItem(self.tr("仅此处"), False)
        if shared:
            if can_replace_all:
                self.scope.addItem(self.tr("所有位置"), True)
            self.scope.setEnabled(can_replace_all)
            layout.addRow(self.tr("范围"), self.scope)
        else:
            self.scope.hide()

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(self.tr("替换"))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(self.tr("取消"))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)


def _tr(message: str) -> str:
    return QCoreApplication.translate("ObjectProperties", message)


def choose_image_input(
    parent: QWidget,
    *,
    replacement: bool = False,
    shared: bool = False,
    can_replace_all: bool = False,
) -> ImageChoice | None:
    """Choose a raster file and, when replacing, how and where to use it."""
    title = _tr("选择替换图片") if replacement else _tr("选择插入图片")
    image_filter = _tr("图片文件 (*.png *.jpg *.jpeg *.webp *.bmp *.tif *.tiff *.gif *.jp2 *.jpx)")
    path, _ = QFileDialog.getOpenFileName(
        parent, title, "", f"{image_filter};;{_tr('所有文件 (*)')}"
    )
    if not path:
        return None
    fit: ImageFit = "fit"
    replace_all = False
    if replacement:
        dialog = _ReplacementDialog(parent, shared=shared, can_replace_all=can_replace_all)
        try:
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return None
            fit = dialog.fit.currentData()
            replace_all = bool(dialog.scope.currentData())
        finally:
            dialog.deleteLater()
    return ImageChoice(Path(path).read_bytes(), fit, replace_all)


def _suffixes(asset: ExtractedImage) -> tuple[str, ...]:
    extension = asset.extension.lstrip(".").casefold()
    if not extension.isascii() or not extension.isalnum() or extension == "pdf":
        raise ValueError(_tr("无法识别导出图片的文件格式"))
    primary = f".{extension}"
    alternatives = {".jpeg": ".jpg", ".jpg": ".jpeg", ".tiff": ".tif", ".tif": ".tiff"}
    alternate = alternatives.get(primary)
    return (primary, alternate) if alternate else (primary,)


def _check_destination(path: Path, suffixes: tuple[str, ...], source: Path | None = None) -> None:
    if source is not None and (
        path.resolve() == source.resolve()
        or (path.is_file() and source.is_file() and path.samefile(source))
    ):
        raise ValueError(_tr("导出的图片不能覆盖当前 PDF"))
    if path.is_symlink():
        raise ValueError(_tr("请选择普通文件作为导出位置"))
    if path.suffix.casefold() not in suffixes:
        raise ValueError(_tr("图片必须保存为 {format} 文件").format(format=suffixes[0]))


def choose_image_output(
    parent: QWidget,
    asset: ExtractedImage,
    *,
    source: Path | None,
    output_directory: Path | None = None,
) -> Path | None:
    """Choose a destination with the extracted encoding's suffix and protect the source."""
    suffixes = _suffixes(asset)
    suffix = suffixes[0]
    suggestion = _tr("图片") if source is None else _tr("{name}-图片").format(name=source.stem)
    suggested = Path(f"{suggestion}{suffix}")
    directory = available_directory(output_directory)
    if directory is None and source is not None:
        directory = source.parent
    if directory is not None:
        suggested = directory / suggested
    patterns = " ".join(f"*{item}" for item in suffixes)
    image_filter = _tr("{format} 图片 ({patterns})").format(
        format=suffix[1:].upper(), patterns=patterns
    )
    title = _tr("导出图片")
    value, _ = QFileDialog.getSaveFileName(
        parent, title, str(suggested), image_filter, options=QFileDialog.Option.DontConfirmOverwrite
    )
    if not value:
        return None
    path = Path(value)
    if not path.suffix:
        path = path.with_suffix(suffix)
    try:
        _check_destination(path, suffixes, source)
    except (OSError, ValueError) as error:
        QMessageBox.warning(parent, title, str(error))
        return None
    if path.exists():
        buttons = QMessageBox.StandardButton
        confirm = QMessageBox.question(
            parent,
            title,
            _tr("文件 {name} 已存在，是否替换？").format(name=path.name),
            buttons.Yes | buttons.No,
            buttons.No,
        )
        if confirm != buttons.Yes:
            return None
    return path


def write_image_output(path: Path, asset: ExtractedImage) -> None:
    """Atomically publish the exact extracted image bytes."""
    _check_destination(path, _suffixes(asset))
    target = QSaveFile(str(path))
    target.setDirectWriteFallback(False)
    if not target.open(QIODevice.OpenModeFlag.WriteOnly):
        raise OSError(target.errorString())
    if target.write(asset.data) != len(asset.data):
        target.cancelWriting()
        raise OSError(target.errorString())
    if not target.commit():
        raise OSError(target.errorString())
