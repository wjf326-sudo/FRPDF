"""Exercise object property submission and local image file dialogs."""

from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QMessageBox,
    QPushButton,
    QWidget,
)
from pytestqt.qtbot import QtBot

from frpdf.core.content_stream import PaintKind
from frpdf.core.objects import ExtractedImage, PageObject
from frpdf.ui.editor.object_options import (
    ObjectProperties,
    choose_image_input,
    choose_image_output,
    write_image_output,
)


def test_properties_submit_one_precise_rectangle_only_on_apply(qtbot: QtBot) -> None:
    properties = ObjectProperties()
    qtbot.addWidget(properties)
    properties.show()
    obj = PageObject(0, 1, PaintKind.IMAGE, (-4.123456, 10.222778, 65.876544, 100.222778), None, ())
    requested = []
    properties.bounds_requested.connect(requested.append)

    properties.set_object(obj)
    x = properties.findChild(QDoubleSpinBox, "objectX")
    y = properties.findChild(QDoubleSpinBox, "objectY")
    width = properties.findChild(QDoubleSpinBox, "objectWidth")
    height = properties.findChild(QDoubleSpinBox, "objectHeight")
    apply = properties.findChild(QPushButton, "applyObjectGeometry")
    assert x and y and width and height and apply
    assert (x.value(), y.value(), width.value(), height.value()) == (-4.123, 10.223, 70, 90)
    assert not requested and not apply.isEnabled()

    width.setValue(100)
    height.setValue(120)
    assert apply.isEnabled() and not requested
    qtbot.mouseClick(apply, Qt.MouseButton.LeftButton)
    assert requested == [pytest.approx((-4.123456, 10.222778, 95.876544, 130.222778))]

    properties.set_object(obj)
    x.selectAll()
    qtbot.keyClicks(x, "-1.125")
    qtbot.keyClick(x, Qt.Key.Key_Return)
    assert len(requested) == 2
    assert requested[1] == pytest.approx((-1.125, 10.222778, 68.875, 100.222778))

    properties.set_object(replace(obj, reason="无法安全编辑"))
    assert not properties.isEnabled() and len(requested) == 2
    properties.set_object(None)
    assert not properties.isEnabled() and len(requested) == 2


@pytest.mark.parametrize("can_replace_all", [False, True])
def test_image_input_reports_selected_fit_and_safe_scope(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, can_replace_all: bool
) -> None:
    chosen = tmp_path / "替换.png"
    chosen.write_bytes(b"example image data")
    parent = QWidget()
    qtbot.addWidget(parent)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(chosen), ""))

    def select_options(dialog: QDialog) -> QDialog.DialogCode:
        fit = dialog.findChild(QComboBox, "imageFit")
        scope = dialog.findChild(QComboBox, "imageReplaceScope")
        assert fit and scope
        assert fit.currentData() == "fit" and scope.currentData() is False
        assert scope.isEnabled() is can_replace_all
        assert scope.count() == 1 + int(can_replace_all)
        fit.setCurrentIndex(fit.findData("fill"))
        scope.setCurrentIndex(scope.count() - 1)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(QDialog, "exec", select_options)
    choice = choose_image_input(
        parent, replacement=True, shared=True, can_replace_all=can_replace_all
    )
    assert choice is not None and choice.data == chosen.read_bytes()
    assert choice.fit == "fill" and choice.shared is can_replace_all


def test_image_export_appends_suffix_checks_overwrite_and_preserves_source(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent = QWidget()
    qtbot.addWidget(parent)
    source = tmp_path / "样本.pdf"
    source.write_bytes(b"original pdf")
    asset = ExtractedImage(b"image bytes", "jpeg")
    warnings = []
    monkeypatch.setattr(
        QMessageBox, "warning", lambda parent, title, message: warnings.append(message)
    )
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args, **kwargs: (str(source), ""))
    assert choose_image_output(parent, asset, source=source) is None
    assert warnings == ["导出的图片不能覆盖当前 PDF"]

    base = tmp_path / "导出"
    target = base.with_suffix(".jpeg")
    target.write_bytes(b"existing image")
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args, **kwargs: (str(base), ""))
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.No)
    assert choose_image_output(parent, asset, source=source) is None
    assert target.read_bytes() == b"existing image"
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    assert choose_image_output(parent, asset, source=source) == target
    write_image_output(target, asset)
    assert target.read_bytes() == asset.data
    assert source.read_bytes() == b"original pdf"
    assert set(tmp_path.iterdir()) == {source, target}


def test_image_export_prefers_configured_folder_when_available(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent = QWidget()
    qtbot.addWidget(parent)
    source = tmp_path / "样本.pdf"
    output = tmp_path / "输出"
    output.mkdir()
    suggestions: list[Path] = []

    def cancel(
        widget: QWidget, title: str, name: str, mask: str, **kwargs: object
    ) -> tuple[str, str]:
        suggestions.append(Path(name))
        return "", ""

    monkeypatch.setattr(QFileDialog, "getSaveFileName", cancel)
    image = ExtractedImage(b"image bytes", "png")
    assert choose_image_output(parent, image, source=source, output_directory=output) is None
    assert suggestions[-1] == output / "样本-图片.png"
    output.rmdir()
    assert choose_image_output(parent, image, source=source, output_directory=output) is None
    assert suggestions[-1] == source.with_name("样本-图片.png")
