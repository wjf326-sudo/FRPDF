"""Drive page object editing through the MainWindow input and action routes."""

from __future__ import annotations

from collections.abc import Iterator
from io import BytesIO
from pathlib import Path
from typing import Literal

import pymupdf
import pytest
from PIL import Image, ImageDraw
from PySide6.QtCore import QEvent, QPoint, QPointF, QSettings, Qt, QTimer
from PySide6.QtGui import QAction, QContextMenuEvent, QHelpEvent, QMouseEvent
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QMenu,
    QPushButton,
    QToolTip,
)
from pytestqt.qtbot import QtBot

from frpdf.app import create_application
from frpdf.core.content_stream import PaintKind
from frpdf.core.document import PdfDocument
from frpdf.core.geometry import Rect
from frpdf.ui.main_window import MainWindow
from frpdf.visual_report import VisualDiff, capture, compare, write_report

PAGE_WIDTH, PAGE_HEIGHT = 380, 280
ORIGINAL_BOX: Rect = (72, 70, 172, 140)
CTRL = Qt.KeyboardModifier.ControlModifier
SHIFT = Qt.KeyboardModifier.ShiftModifier
LEFT = Qt.MouseButton.LeftButton
REPORT = Path(__file__).resolve().parents[2] / "reports" / "visual" / "m73"
type Raster = tuple[bytes, ...]


@pytest.fixture(scope="module")
def object_ui_report() -> Iterator[list[tuple[str, VisualDiff]]]:
    cases: list[tuple[str, VisualDiff]] = []
    yield cases
    if cases:
        path = write_report(REPORT, cases)
        html = path.read_text(encoding="utf-8").replace(
            "文字编辑视觉回归", "图片与图形界面视觉回归"
        )
        path.write_text(html, encoding="utf-8")


@pytest.fixture
def application_font(qapp: QApplication) -> Iterator[None]:
    original = qapp.font()
    create_application()
    yield
    qapp.setFont(original)


def _jpeg(width: int, height: int, base: str, stripe: str) -> bytes:
    image = Image.new("RGB", (width, height), base)
    draw = ImageDraw.Draw(image)
    for x in range(2, width, 6):
        draw.line((x, 0, x + 4, height), width=2, fill=stripe)
    output = BytesIO()
    image.save(output, format="JPEG", quality=95, subsampling=0)
    return output.getvalue()


def _sample(
    picture: bytes,
    *,
    matrix: bytes = b"100 0 0 70 72 140",
    clip: Literal["none", "dedicated", "shared"] = "none",
    overlap_text: bool = False,
    image_background: bool = False,
) -> bytes:
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=PAGE_WIDTH, height=PAGE_HEIGHT)
        xref = page.insert_image((0, 0, 20, 20), stream=picture)
        name = page.get_images()[0][7].encode("ascii")
        body = b"q .18 .47 .51 rg 308 67 26 48 re f Q\n"
        if image_background:
            back = _jpeg(24, 16, "#e0ebf0", "#d4e3ed")
            ref = page.insert_image((0, 0, 20, 20), stream=back)
            back_name = next(image[7] for image in page.get_images() if image[0] == ref)
            body = b"q 380 0 0 280 0 0 cm /" + back_name.encode("ascii") + b" Do Q\n" + body
        body += b"q " + matrix + b" cm "
        if clip != "none":
            body += (
                b".09 .13 m .85 .13 l .97 .13 .96 .68 .76 .87 c "
                b".55 1 .17 .88 .13 .65 c h .33 .30 .18 .25 re W* n "
            )
        body += b"q /" + name + b" Do Q "
        if clip == "shared":
            body += b".53 .22 .35 rg .65 .16 .12 .09 re f "
        body += b"Q\n"
        ref = pdf.get_new_xref()
        pdf.update_object(ref, "<<>>")
        pdf.update_stream(ref, body)
        page.set_contents(ref)
        if overlap_text:
            page.insert_text((80, 103), "Overlay editable", fontsize=13)
        peer = pdf.new_page(width=PAGE_WIDTH, height=PAGE_HEIGHT)
        peer.insert_image((90, 85, 190, 155), xref=xref, keep_proportion=False)
        return pdf.tobytes(garbage=3, deflate=True)


def _action(window: MainWindow, name: str) -> QAction:
    action = window.findChild(QAction, name)
    assert action is not None, name
    return action


def _open(qtbot: QtBot, tmp_path: Path, source: bytes, *, edit: bool = True) -> MainWindow:
    path = tmp_path / "objects.pdf"
    path.write_bytes(source)
    window = MainWindow(QSettings(str(tmp_path / "objects.ini"), QSettings.Format.IniFormat))
    qtbot.addWidget(window, before_close_func=lambda item: item.set_document(None))
    window.resize(1080, 780)
    window.show()
    window.activateWindow()
    assert window.open_path(path)
    qtbot.waitUntil(window.isActiveWindow)
    window.view.goto_page(0)
    window.view.set_zoom(72 / window.view.logicalDpiX())
    assert window.view.transform().m11() == pytest.approx(1)
    if edit:
        _action(window, "editModeAction").trigger()
        assert _action(window, "editModeAction").isChecked()
    return window


def _document(window: MainWindow) -> PdfDocument:
    document = window.document
    assert document is not None
    return document


def _pixels(document: PdfDocument) -> Raster:
    return tuple(document.render(i, 2).samples for i in range(document.page_count))


def _point(window: MainWindow, x: float, y: float) -> QPoint:
    scene = window.view.page_item(0).mapToScene(QPointF(x, y))
    point = window.view.mapFromScene(scene)
    assert window.view.viewport().rect().contains(point)
    return point


def _select(qtbot: QtBot, window: MainWindow, x: float, y: float) -> None:
    qtbot.mouseClick(window.view.viewport(), LEFT, pos=_point(window, x, y))
    assert window.object_editing.selected is not None


def _selected_box(window: MainWindow) -> Rect:
    selected = window.object_editing.selected
    assert selected is not None and selected.kind == PaintKind.IMAGE
    return selected.bbox


def _drag(
    qtbot: QtBot,
    window: MainWindow,
    start: QPoint,
    stop: QPoint,
    *,
    modifiers: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
) -> None:
    viewport = window.view.viewport()
    qtbot.mousePress(viewport, LEFT, modifiers, start)
    if modifiers:
        move = QMouseEvent(
            QEvent.Type.MouseMove,
            QPointF(stop),
            QPointF(viewport.mapToGlobal(stop)),
            Qt.MouseButton.NoButton,
            LEFT,
            modifiers,
        )
        QApplication.sendEvent(viewport, move)
    else:
        qtbot.mouseMove(viewport, stop)
    qtbot.mouseRelease(viewport, LEFT, modifiers, stop)


def _history(qtbot: QtBot, window: MainWindow, snapshots: list[Raster]) -> None:
    document = _document(window)
    window.activateWindow()
    qtbot.waitUntil(window.isActiveWindow)
    window.view.setFocus()
    for expected in reversed(snapshots[:-1]):
        revision = document.revision(0)
        assert _action(window, "undoAction").isEnabled()
        qtbot.keyClick(window.view, Qt.Key.Key_Z, CTRL)
        qtbot.waitUntil(lambda previous=revision: document.revision(0) != previous)
        assert _pixels(document) == expected
    assert not document.can_undo
    for expected in snapshots[1:]:
        revision = document.revision(0)
        assert _action(window, "redoAction").isEnabled()
        qtbot.keyClick(window.view, Qt.Key.Key_Y, CTRL)
        qtbot.waitUntil(lambda previous=revision: document.revision(0) != previous)
        assert _pixels(document) == expected
    assert not document.can_redo


@pytest.mark.visual
def test_drag_clipped_image_with_mouse_matches_reference_and_history(
    qtbot: QtBot,
    tmp_path: Path,
    object_ui_report: list[tuple[str, VisualDiff]],
    application_font: None,
) -> None:
    picture = _jpeg(30, 21, "#385f93", "#e9bf65")
    initial_source = _sample(picture, clip="dedicated")
    window = _open(qtbot, tmp_path, initial_source)
    document = _document(window)
    initial = _pixels(document)
    original_image = capture(document._pdf[0])
    viewport = window.view.viewport()
    origin = _point(window, 142, 103)
    destination = origin + QPoint(60, 30)
    assert viewport.rect().contains(destination)
    assert window.object_editing.selected is None and not window.object_properties.isVisible()
    qtbot.mousePress(viewport, LEFT, pos=origin)
    qtbot.waitUntil(
        lambda: window.object_properties.isVisible() and _point(window, 142, 103) != origin
    )
    assert _selected_box(window) == pytest.approx(ORIGINAL_BOX)
    qtbot.mouseMove(viewport, destination)
    assert _pixels(document) == initial and not document.can_undo
    frame = window.object_editing.frame
    assert frame is not None and frame.rect().getCoords() == pytest.approx((132, 100, 232, 170))
    qtbot.mouseRelease(viewport, LEFT, pos=destination)
    assert _selected_box(window) == pytest.approx((132, 100, 232, 170), abs=0.01)
    after = _pixels(document)
    native = document._pdf[0].get_image_info()
    assert native[0]["bbox"] == pytest.approx((132, 100, 232, 170), abs=0.01)
    with pymupdf.open(
        stream=_sample(picture, matrix=b"100 0 0 70 132 110", clip="dedicated")
    ) as ref:
        assert after[0] == capture(ref[0]).tobytes()
    display = compare(
        original_image, capture(document._pdf[0]), document._pdf[0].rect, (72, 70, 232, 170)
    )
    object_ui_report.append(("实际拖动：曲线和内孔裁剪与图片同行", display))
    assert display.inside_changed > 0 and display.outside_changed == 0
    assert after[1] == initial[1]
    _history(qtbot, window, [initial, after])
    assert (tmp_path / "objects.pdf").read_bytes() == initial_source
    _select(qtbot, window, 202, 133)
    qtbot.waitUntil(lambda: 0 in window.view._displayed)
    REPORT.mkdir(parents=True, exist_ok=True)
    assert window.grab().save(str(REPORT / "selected-object-window.png"))


def test_shift_resize_keyboard_geometry_and_delete_are_individual_steps(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window = _open(qtbot, tmp_path, _sample(_jpeg(30, 21, "#4b865e", "#eaddaa")))
    document = _document(window)
    history = [_pixels(document)]
    _select(qtbot, window, 115, 104)
    handle_positions = [
        (point.pos().x(), point.pos().y()) for point in window.object_editing.handles
    ]
    assert handle_positions == [
        (72, 70),
        (122, 70),
        (172, 70),
        (172, 105),
        (172, 140),
        (122, 140),
        (72, 140),
        (72, 105),
    ]
    _drag(qtbot, window, _point(window, 172, 140), _point(window, 224, 153), modifiers=SHIFT)
    x0, y0, x1, y1 = _selected_box(window)
    assert (x0, y0) == pytest.approx((72, 70), abs=0.01)
    assert x1 > 177 and y1 > 145
    assert (x1 - x0) / (y1 - y0) == pytest.approx(100 / 70, abs=0.01)
    history.append(_pixels(document))

    qtbot.keyClick(window.view, Qt.Key.Key_Right)
    assert _selected_box(window) == pytest.approx((x0 + 1, y0, x1 + 1, y1), abs=0.01)
    history.append(_pixels(document))
    qtbot.keyClick(window.view, Qt.Key.Key_Down, SHIFT)
    assert _selected_box(window) == pytest.approx((x0 + 1, y0 + 10, x1 + 1, y1 + 10), abs=0.01)
    history.append(_pixels(document))

    for name, value in (
        ("objectX", 54),
        ("objectY", 146),
        ("objectWidth", 88),
        ("objectHeight", 58),
    ):
        field = window.object_properties.findChild(QDoubleSpinBox, name)
        assert field is not None and field.isEnabled()
        field.setFocus()
        field.selectAll()
        qtbot.keyClicks(field, str(value))
    apply = window.object_properties.findChild(QPushButton, "applyObjectGeometry")
    assert apply is not None and apply.isEnabled()
    qtbot.mouseClick(apply, LEFT)
    assert _selected_box(window) == pytest.approx((54, 146, 142, 204), abs=0.01)
    history.append(_pixels(document))

    window.view.setFocus()
    qtbot.keyClick(window.view, Qt.Key.Key_Delete)
    assert window.object_editing.selected is None and not document._pdf[0].get_image_info()
    history.append(_pixels(document))
    assert len({entry[0] for entry in history}) == len(history)
    assert all(entry[1] == history[0][1] for entry in history)
    _history(qtbot, window, history)


def _context_menu(qtbot: QtBot, window: MainWindow, point: QPoint, desired: str) -> list[str]:
    visible: list[str] = []
    selected: list[str] = []
    viewport = window.view.viewport()
    timer = QTimer()

    def respond() -> None:
        menu = QApplication.activePopupWidget()
        if not isinstance(menu, QMenu):
            return
        timer.stop()
        visible.extend(item.objectName() for item in menu.actions())
        choice = next((action for action in menu.actions() if action.objectName() == desired), None)
        if choice is None or not choice.isEnabled():
            menu.close()
            return
        selected.append(desired)
        qtbot.mouseClick(menu, LEFT, pos=menu.actionGeometry(choice).center())

    timer.timeout.connect(respond)
    timer.start(5)
    event = QContextMenuEvent(QContextMenuEvent.Reason.Mouse, point, viewport.mapToGlobal(point))
    try:
        QApplication.sendEvent(viewport, event)
        qtbot.waitUntil(lambda: bool(visible), timeout=1500)
    finally:
        timer.stop()
    assert selected == [desired], visible
    return visible


def _replacement_menu(qtbot: QtBot, window: MainWindow, target: QPoint) -> None:
    decisions = []
    timer = QTimer()
    watchdog = QTimer()
    watchdog.setSingleShot(True)

    def confirm() -> None:
        dialog = QApplication.activeModalWidget()
        if not isinstance(dialog, QDialog) or dialog.objectName() != "imageReplacementOptions":
            return
        timer.stop()
        fit = dialog.findChild(QComboBox, "imageFit")
        scope = dialog.findChild(QComboBox, "imageReplaceScope")
        buttons = dialog.findChild(QDialogButtonBox)
        if fit is None or scope is None or buttons is None:
            dialog.reject()
            return
        decisions.append((fit.currentData(), scope.currentData(), scope.count()))
        button = buttons.button(QDialogButtonBox.StandardButton.Ok)
        qtbot.mouseClick(button, LEFT)

    timer.timeout.connect(confirm)
    timer.start(5)

    def cancel_unhandled_modal() -> None:
        dialog = QApplication.activeModalWidget()
        if isinstance(dialog, QDialog):
            dialog.reject()

    watchdog.timeout.connect(cancel_unhandled_modal)
    watchdog.start(1500)
    try:
        _context_menu(qtbot, window, target, "replaceImageObjectAction")
    finally:
        watchdog.stop()
        timer.stop()
    assert decisions == [("fit", False, 2)]


def test_shared_image_context_replace_export_and_delete_stay_local(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    picture = _jpeg(30, 21, "#cf874b", "#f0d4af")
    replacement = _jpeg(12, 24, "#3065ad", "#ceeaf4")
    window = _open(qtbot, tmp_path, _sample(picture))
    document = _document(window)
    initial = _pixels(document)
    _select(qtbot, window, 125, 105)
    output = tmp_path / "saved-image.jpg"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args, **kwargs: (str(output), ""))
    actions = _context_menu(qtbot, window, _point(window, 125, 105), "exportImageObjectAction")
    assert {"replaceImageObjectAction", "exportImageObjectAction", "deletePageObjectAction"} <= set(
        actions
    )
    assert output.read_bytes() == picture
    assert not document.can_undo and _pixels(document) == initial

    replacement_path = tmp_path / "replacement.jpg"
    replacement_path.write_bytes(replacement)
    monkeypatch.setattr(
        QFileDialog, "getOpenFileName", lambda *args, **kwargs: (str(replacement_path), "")
    )
    _replacement_menu(qtbot, window, _point(window, 125, 105))
    replaced = _pixels(document)
    assert replaced[0] != initial[0] and replaced[1] == initial[1]
    assert document._pdf[0].get_image_info()[0]["bbox"] == pytest.approx(
        (104.5, 70, 139.5, 140), abs=0.01
    )
    _context_menu(qtbot, window, _point(window, 125, 105), "deletePageObjectAction")
    removed = _pixels(document)
    assert not document._pdf[0].get_image_info() and removed[1] == initial[1]
    _history(qtbot, window, [initial, replaced, removed])


def test_insert_image_via_action_then_drag_and_cancel(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    picture = _jpeg(30, 21, "#cf874b", "#f0d4af")
    window = _open(qtbot, tmp_path, _sample(picture), edit=False)
    document = _document(window)
    initial = _pixels(document)
    incoming = tmp_path / "insert.jpg"
    incoming.write_bytes(_jpeg(24, 12, "#3065ad", "#ceeaf4"))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args, **kwargs: (str(incoming), ""))
    insert = _action(window, "insertImageAction")
    assert insert.isEnabled()
    insert.trigger()
    assert _action(window, "editModeAction").isChecked()
    qtbot.keyClick(window.view, Qt.Key.Key_Escape)
    assert not document.can_undo and _pixels(document) == initial
    insert.trigger()
    _drag(qtbot, window, _point(window, 210, 170), _point(window, 290, 250))
    assert _selected_box(window) == pytest.approx((210, 190, 290, 230))
    assert len(document._pdf[0].get_image_info()) == 2
    after = _pixels(document)
    assert after[1] == initial[1] and after[0] != initial[0]
    _history(qtbot, window, [initial, after])


def test_background_selection_requires_explicit_toggle(qtbot: QtBot, tmp_path: Path) -> None:
    window = _open(
        qtbot,
        tmp_path,
        _sample(_jpeg(30, 21, "#cf874b", "#f0d4af"), image_background=True),
    )
    toggle = _action(window, "showPageBackgroundObjectsAction")
    assert not toggle.isChecked()
    viewport = window.view.viewport()
    qtbot.mouseClick(viewport, LEFT, pos=_point(window, 32, 35))
    assert window.object_editing.selected is None
    toggle.trigger()
    _select(qtbot, window, 32, 35)
    assert window.object_editing.selected.is_background
    assert _selected_box(window) == pytest.approx((0, 0, PAGE_WIDTH, PAGE_HEIGHT))
    toggle.trigger()
    assert window.object_editing.selected is None
    assert not _document(window).can_undo


def test_text_overlap_keeps_double_click_for_text_and_reader_mode_keeps_no_object_selection(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    picture = _jpeg(30, 21, "#b8d7d5", "#d5e9e8")
    window = _open(
        qtbot,
        tmp_path,
        _sample(picture, overlap_text=True),
        edit=False,
    )
    document = _document(window)
    point = _point(window, 100, 99)
    qtbot.mouseClick(window.view.viewport(), LEFT, pos=point)
    assert window.object_editing.selected is None
    _action(window, "editModeAction").trigger()
    _select(qtbot, window, 151, 120)
    qtbot.mouseClick(window.view.viewport(), LEFT, pos=_point(window, 100, 99))
    assert window.object_editing.selected is None
    output = tmp_path / "underneath.jpg"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args, **kwargs: (str(output), ""))
    _context_menu(qtbot, window, _point(window, 100, 99), "exportImageObjectAction")
    assert output.read_bytes() == picture and window.object_editing.selected is not None
    qtbot.mouseDClick(window.view.viewport(), LEFT, pos=_point(window, 100, 99))
    qtbot.waitUntil(lambda: window.text_editing.editor is not None)
    assert window.object_editing.selected is None
    assert "Overlay editable" in window.text_editing.editor.text()
    qtbot.keyClick(window.view, Qt.Key.Key_Escape)
    assert window.text_editing.editor is None and not document.can_undo


def test_shared_curve_clipped_image_is_not_selectable_and_explains_why(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window = _open(qtbot, tmp_path, _sample(_jpeg(30, 21, "#b8d7d5", "#d5e9e8"), clip="shared"))
    document = _document(window)
    before = _pixels(document)
    viewport = window.view.viewport()
    point = _point(window, 142, 103)
    qtbot.mouseMove(viewport, point)
    event = QHelpEvent(QEvent.Type.ToolTip, point, viewport.mapToGlobal(point))
    QApplication.sendEvent(viewport, event)
    message = QToolTip.text() or window.statusBar().currentMessage()
    QToolTip.hideText()
    assert "裁剪" in message
    qtbot.mouseClick(viewport, LEFT, pos=point)
    assert window.object_editing.selected is None
    assert not document.can_undo and _pixels(document) == before
