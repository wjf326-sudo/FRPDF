"""Check the editor's real Qt positions, IME handling, and PDF output."""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest
from PySide6.QtCore import QLocale, QPointF, QRectF, Qt
from PySide6.QtGui import QInputMethodEvent, QKeyEvent, QRawFont, QTextCursor
from PySide6.QtWidgets import QGraphicsScene
from pytestqt.qtbot import QtBot

from frpdf.core.document import PdfDocument
from frpdf.core.fonts import FontRequest, FontResolver, FontRun
from frpdf.core.text_edit import TextEditError, add_text, replace_block
from frpdf.core.text_model import Align, extract_blocks
from frpdf.ui.editor.text_block_editor import TextBlockEditor
from frpdf.ui.viewer.page_view import PageView

CORPUS = Path(__file__).resolve().parents[1] / "corpus" / "synthetic"


def _blank_pdf() -> bytes:
    with pymupdf.open() as document:
        document.new_page(width=360, height=280)
        return document.tobytes()


def _view(qtbot: QtBot) -> tuple[PageView, QGraphicsScene]:
    view = PageView()
    qtbot.addWidget(view)
    scene = view.scene()
    view.setSceneRect(0, 0, 620, 600)
    view.resize(620, 600)
    view.show()
    view.activateWindow()
    view.setFocus()
    qtbot.waitUntil(view.hasFocus)
    return view, scene


def _qt_line_ends(editor: TextBlockEditor) -> list[QPointF]:
    endpoints = []
    block = editor.document().firstBlock()
    while block.isValid():
        layout = block.layout()
        for number in range(layout.lineCount()):
            line = layout.lineAt(number)
            ends = []
            for run in line.glyphRuns():
                advances = run.rawFont().advancesForGlyphIndexes(
                    run.glyphIndexes(), QRawFont.LayoutFlag.UseDesignMetrics
                )
                for position, advance in zip(run.positions(), advances, strict=True):
                    ends.append(editor.mapToParent(layout.position() + position + advance))
            if ends:
                endpoints.append(max(ends, key=QPointF.x))
        block = block.next()
    return endpoints


@pytest.mark.parametrize("locale_name", ["zh_CN", "en_US"])
def test_preserves_baseline_spaces_and_caret_on_offset_page(qtbot: QtBot, locale_name: str) -> None:
    previous_locale = QLocale()
    QLocale.setDefault(QLocale(locale_name))
    try:
        _, scene = _view(qtbot)
        page = scene.addRect(0, 0, 612, 792)
        page.setPos(23, 115)
        with PdfDocument.open(CORPUS / "zh_en_mixed.pdf") as document:
            (block,) = extract_blocks(document, 0)
            editor = TextBlockEditor(
                block, block.bbox, FontResolver(system_fonts=()), document, 0, page
            )
            editor.begin_at(QPointF(126, 155))
            assert editor.text() == block.text and "\u00a0" in editor.text()
            assert 0 < editor.textCursor().position() < len(block.text)
            runs = editor.positioned_runs()
            preview_text = "".join(run.text for run in runs)
            assert "\u00a0" in preview_text and preview_text.endswith("2026")
            assert runs[0].x == pytest.approx(block.bbox[0], abs=0.01)
            assert runs[0].baseline == pytest.approx(block.lines[0].baseline, abs=0.01)
            assert not document.is_dirty and not document.can_undo
    finally:
        QLocale.setDefault(previous_locale)


def test_initial_editor_resolves_once_for_all_lines_using_the_same_face(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, scene = _view(qtbot)
    parent = scene.addRect(0, 0, 612, 792)
    resolver = FontResolver(system_fonts=(), compact_cff=True)
    resolve = resolver.resolve
    requests = []

    def record(
        text: str,
        request: FontRequest,
        *,
        document: PdfDocument | None = None,
        page_index: int | None = None,
    ) -> tuple[FontRun, ...]:
        requests.append((text, request))
        return resolve(text, request, document=document, page_index=page_index)

    monkeypatch.setattr(resolver, "resolve", record)
    with PdfDocument.open(CORPUS / "two_column.pdf") as document:
        block = extract_blocks(document, 0)[0]
        assert len(block.lines) == 2
        editor = TextBlockEditor(block, block.bbox, resolver, document, 0, parent)
        assert editor.text() == block.text
        assert len(requests) == 1 and set(requests[0][0]) == set(block.text) - {"\n"}
        assert len({run.style.font.fingerprint for run in editor.positioned_runs()}) == 1


def test_fractional_mixed_font_preview_and_pdf_layout_agree(qtbot: QtBot, tmp_path: Path) -> None:
    view, scene = _view(qtbot)
    parent = scene.addRect(0, 0, 360, 280)
    parent.setPos(31, 44)
    resolver = FontResolver(system_fonts=())
    (sans,) = resolver.resolve("中文 AB", FontRequest("黑体"))
    (serif,) = resolver.resolve("宋体 XYZ", FontRequest("宋体", bold=True))
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=360, height=280)
        first_font = sans.face.mupdf_font()
        writer = pymupdf.TextWriter(page.rect)
        writer.append((42, 56), "中文 AB", font=first_font, fontsize=16.5)
        writer.write_text(page, color=(0.1, 0.3, 0.7))
        writer = pymupdf.TextWriter(page.rect)
        next_x = 42 + first_font.text_length("中文 AB", fontsize=16.5)
        writer.append((next_x, 56), "宋体 XYZ", font=serif.face.mupdf_font(), fontsize=20.25)
        writer.write_text(page, color=(0.65, 0.15, 0.1))
        source = pdf.tobytes()

    with PdfDocument.from_bytes(source) as document:
        (original,) = extract_blocks(document, 0)
        editor = TextBlockEditor(original, original.bbox, resolver, document, 0, parent)
        editor.begin_at(QPointF(50, 55))
        editor.set_text_width(82)
        before_zoom = editor.positioned_runs()
        assert {run.style.size for run in before_zoom} == {16.5, 20.25}
        assert len({run.style.color for run in before_zoom}) == 2
        assert len({run.style.font.fingerprint for run in before_zoom}) == 2
        assert len({run.baseline for run in before_zoom}) > 1
        endpoints = _qt_line_ends(editor)
        view.scale(2.25, 2.25)
        assert editor.positioned_runs() == before_zoom

    path = tmp_path / "saved-layout.pdf"
    with PdfDocument.from_bytes(_blank_pdf()) as output:
        add_text(output, 0, before_zoom)
        output.save_as(path)
    with pymupdf.open(path) as reread:
        actual = [
            (chr(code), x, y, box[2])
            for span in reread[0].get_texttrace()
            for code, _, (x, y), box in span["chars"]
        ]
        for run in before_zoom:
            char, x, y, right = min(
                (entry for entry in actual if entry[0] == run.text),
                key=lambda entry: abs(run.x - entry[1]) + abs(run.baseline - entry[2]),
            )
            assert char == run.text
            assert (x, y) == pytest.approx((run.x, run.baseline), abs=0.025)
            advance = run.style.font.mupdf_font().text_length(char, fontsize=run.style.size)
            assert right == pytest.approx(run.x + advance, abs=0.1)
        for endpoint in endpoints:
            pdf_end = max(right for _, _, y, right in actual if abs(y - endpoint.y()) < 0.025)
            assert abs(pdf_end - endpoint.x()) < 1.0


def test_ime_preedit_never_enters_pdf_runs_and_commit_inserts_once(qtbot: QtBot) -> None:
    view, scene = _view(qtbot)
    page = scene.addRect(0, 0, 360, 280)
    page.setPos(27, 46)
    with PdfDocument.from_bytes(_blank_pdf()) as document:
        editor = TextBlockEditor(
            None, (55, 72, 210, 125), FontResolver(system_fonts=()), document, 0, page
        )
        editor.begin_at(QPointF(55, 72))
        assert scene.focusItem() is editor
        assert scene.sendEvent(editor, QInputMethodEvent("zhong", []))
        assert editor.composing and editor.text() == ""
        assert editor.document().firstBlock().layout().preeditAreaText() == "zhong"
        with pytest.raises(TextEditError, match="输入法"):
            editor.positioned_runs()
        with pytest.raises(TextEditError, match="输入法"):
            editor.apply_format(bold=True)
        with qtbot.assertNotEmitted(editor.commit_requested):
            event = QKeyEvent(
                QKeyEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier
            )
            scene.sendEvent(editor, event)

        event = QInputMethodEvent()
        event.setCommitString("中𠂇")
        assert scene.sendEvent(editor, event)
        assert not editor.composing and editor.text() == "中𠂇"
        assert "".join(run.text for run in editor.positioned_runs()) == "中𠂇"

        local = editor.inputMethodQuery(Qt.InputMethodQuery.ImCursorRectangle)
        viewport = QRectF(view.inputMethodQuery(Qt.InputMethodQuery.ImCursorRectangle))
        scene_rect = editor.mapRectToScene(local)
        cursor_in_view = view.mapFromScene(scene_rect.topLeft()) + view.viewport().pos()
        assert viewport.topLeft().x() == pytest.approx(cursor_in_view.x(), abs=1)
        assert viewport.topLeft().y() == pytest.approx(cursor_in_view.y(), abs=1)

        with qtbot.waitSignal(editor.commit_requested):
            qtbot.keyClick(view.viewport(), Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
        with qtbot.waitSignal(editor.cancel_requested):
            qtbot.keyClick(view.viewport(), Qt.Key.Key_Escape)
        assert not document.is_dirty and not document.can_undo


def test_rejects_newly_typed_missing_glyph_without_touching_pdf(qtbot: QtBot) -> None:
    _, scene = _view(qtbot)
    page = scene.addRect(0, 0, 360, 280)
    with PdfDocument.from_bytes(_blank_pdf()) as document:
        editor = TextBlockEditor(
            None, (55, 72, 210, 125), FontResolver(system_fonts=()), document, 0, page
        )
        editor.begin_at(QPointF(55, 72))
        cursor = editor.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertText("中\U0010fffe")
        with pytest.raises(TextEditError, match="U\\+10FFFE"):
            editor.positioned_runs()
        assert editor.text() == "中\U0010fffe" and not document.is_dirty


def test_formatting_a_reverse_selection_preserves_surrounding_style_and_undo(
    qtbot: QtBot, tmp_path: Path
) -> None:
    _, scene = _view(qtbot)
    page = scene.addRect(0, 0, 360, 280)
    with PdfDocument.from_bytes(_blank_pdf()) as document:
        editor = TextBlockEditor(
            None, (55, 72, 280, 125), FontResolver(system_fonts=()), document, 0, page
        )
        cursor = editor.textCursor()
        cursor.insertText("甲𠂇乙丙")
        cursor.setPosition(3)
        cursor.setPosition(0, QTextCursor.MoveMode.KeepAnchor)
        with qtbot.waitSignal(editor.format_changed):
            editor.setTextCursor(cursor)

        with qtbot.waitSignal(editor.format_changed):
            editor.apply_format(
                size=19.5, color=0x173B68, bold=True, italic=True, underline=True, strike=True
            )
        assert (editor.textCursor().anchor(), editor.textCursor().position()) == (3, 0)
        state = editor.format_state()
        assert (state.size, state.color, state.bold, state.italic) == (19.5, 0x173B68, True, True)
        assert state.underline and state.strike
        runs = editor.positioned_runs()
        assert [run.text for run in runs] == ["甲", "𠂇", "乙", "丙"]
        assert [run.style.size for run in runs] == [19.5, 19.5, 12, 12]
        assert [run.style.color for run in runs] == [0x173B68, 0x173B68, 0, 0]
        assert [run.style.strike for run in runs] == [True, True, False, False]

        editor.document().undo()
        assert editor.text() == "甲𠂇乙丙"
        assert all(
            run.style.size == 12 and not run.style.underline for run in editor.positioned_runs()
        )
        assert not document.is_dirty and not document.can_undo

    saved = tmp_path / "selected-format.pdf"
    with PdfDocument.from_bytes(_blank_pdf()) as written:
        add_text(written, 0, runs)
        written.save_as(saved)
    with pymupdf.open(saved) as pdf:
        assert "".join(pdf[0].get_text().splitlines()) == "甲𠂇乙丙"
        assert len(pdf[0].get_drawings()) == 4


def test_paragraph_alignment_can_target_selection_or_whole_draft(qtbot: QtBot) -> None:
    _, scene = _view(qtbot)
    page = scene.addRect(0, 0, 360, 280)
    with PdfDocument.from_bytes(_blank_pdf()) as document:
        editor = TextBlockEditor(
            None, (55, 72, 285, 160), FontResolver(system_fonts=()), document, 0, page
        )
        cursor = editor.textCursor()
        cursor.insertText("第一段文字\n第二段文字")
        cursor.setPosition(1)
        cursor.setPosition(2, QTextCursor.MoveMode.KeepAnchor)
        editor.setTextCursor(cursor)
        editor.apply_format(align=Align.RIGHT, line_pitch=36.5)
        assert (
            editor.format_state().align is Align.RIGHT and editor.format_state().line_pitch == 36.5
        )
        last = editor.document().lastBlock()
        assert last.blockFormat().alignment() != Qt.AlignmentFlag.AlignRight

        cursor.setPosition(last.position())
        editor.setTextCursor(cursor)
        editor.apply_format(size=13.5, align=Align.CENTER, line_pitch=25.25)
        assert (editor.format_state().size, editor.format_state().align) == (13.5, Align.CENTER)
        assert (
            editor.document().firstBlock().blockFormat().alignment()
            == Qt.AlignmentFlag.AlignHCenter
        )
        baselines = sorted({run.baseline for run in editor.positioned_runs()})
        assert baselines[1] - baselines[0] == pytest.approx(25.25, abs=0.01)
        editor.document().undo()
        assert (
            editor.document().firstBlock().blockFormat().alignment() == Qt.AlignmentFlag.AlignRight
        )
        assert (
            editor.document().lastBlock().blockFormat().alignment() != Qt.AlignmentFlag.AlignHCenter
        )
        assert all(run.style.size == 12 for run in editor.positioned_runs())


def test_switching_back_to_original_prefers_the_existing_embedded_face(qtbot: QtBot) -> None:
    _, scene = _view(qtbot)
    parent = scene.addRect(0, 0, 360, 280)
    original_text = "检验原嵌入字体"
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=360, height=280)
        writer = pymupdf.TextWriter(page.rect)
        writer.append((45, 100), original_text, font=pymupdf.Font("china-ss"), fontsize=16)
        writer.write_text(page)
        content = pdf.tobytes()

    with PdfDocument.from_bytes(content) as document:
        (block,) = extract_blocks(document, 0)
        resolver = FontResolver(system_fonts=(), compact_cff=True)
        editor = TextBlockEditor(block, block.bbox, resolver, document, 0, parent)
        editor._system_resolver = resolver
        original = editor.positioned_runs()[0].style.font
        assert original.source == "embedded" and editor.format_state().family == ""

        editor.apply_format(family="Noto Serif SC", size=21.25)
        assert editor.format_state().family == "Noto Serif SC"
        alternative = editor.positioned_runs()[0].style.font
        assert alternative.fingerprint != original.fingerprint
        editor.apply_format(family="")
        restored = editor.positioned_runs()
        assert editor.format_state().family == "" and editor.format_state().size == 21.25
        assert all(run.style.font.fingerprint == original.fingerprint for run in restored)
        assert restored[0].baseline == pytest.approx(block.lines[0].baseline, abs=0.01)
        editor.document().undo()
        assert all(
            run.style.font.fingerprint == alternative.fingerprint
            for run in editor.positioned_runs()
        )


def test_new_character_fallback_preserves_the_request_for_a_regular_face(qtbot: QtBot) -> None:
    _, scene = _view(qtbot)
    parent = scene.addRect(0, 0, 360, 280)
    source = "宋体粗字"
    resolver = FontResolver(system_fonts=(), compact_cff=True)
    (original,) = FontResolver(system_fonts=()).resolve(source, FontRequest("宋体", bold=True))
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=360, height=280)
        writer = pymupdf.TextWriter(page.rect)
        writer.append((55, 100), source, font=original.face.mupdf_font(), fontsize=16)
        writer.write_text(page)
        data = pdf.tobytes()

    with PdfDocument.from_bytes(data) as document:
        (block,) = extract_blocks(document, 0)
        editor = TextBlockEditor(block, block.bbox, resolver, document, 0, parent)
        assert all(run.style.font.bold for run in editor.positioned_runs())
        editor.apply_format(bold=False)
        cursor = editor.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertText("龘")
        assert editor.text() == source + "龘"
        assert all(
            not run.style.bold and not run.style.font.bold for run in editor.positioned_runs()
        )


def test_empty_draft_uses_new_typing_format_and_rejects_invalid_updates(qtbot: QtBot) -> None:
    _, scene = _view(qtbot)
    page = scene.addRect(0, 0, 360, 280)
    with PdfDocument.from_bytes(_blank_pdf()) as document:
        editor = TextBlockEditor(
            None, (55, 72, 210, 125), FontResolver(system_fonts=()), document, 0, page
        )
        editor.apply_format(size=14.5, color=0x552200, underline=True)
        before = editor.format_state()
        assert before.size == 14.5 and before.color == 0x552200 and before.underline
        with pytest.raises(TextEditError, match="字号"):
            editor.apply_format(size=-1, color=0xFF00AA)
        assert editor.format_state() == before
        cursor = editor.textCursor()
        cursor.insertText("新文字")
        assert all(
            run.style.size == 14.5 and run.style.underline for run in editor.positioned_runs()
        )


def test_stopped_draft_does_not_run_pending_style_after_pdf_closes(qtbot: QtBot) -> None:
    _, scene = _view(qtbot)
    page = scene.addRect(0, 0, 360, 280)
    with PdfDocument.from_bytes(_blank_pdf()) as document:
        editor = TextBlockEditor(
            None,
            (55, 72, 210, 125),
            FontResolver(system_fonts=(), compact_cff=True),
            document,
            0,
            page,
        )
        cursor = editor.textCursor()
        cursor.insertText("随后取消")
        assert editor._refresh.isActive()
        editor.stop()
        assert not editor._refresh.isActive()
    editor._apply_pending_style()


def test_shrink_preserves_relative_formats_caret_and_one_local_undo(qtbot: QtBot) -> None:
    _, scene = _view(qtbot)
    page = scene.addRect(0, 0, 360, 280)
    with PdfDocument.from_bytes(_blank_pdf()) as document:
        editor = TextBlockEditor(
            None, (42, 60, 147, 96), FontResolver(system_fonts=()), document, 0, page
        )
        assert editor.fits_frame() and editor.shrink_to_frame()
        assert not editor.document().isUndoAvailable()
        cursor = editor.textCursor()
        cursor.insertText("Alpha Beta Gamma Delta Epsilon Zeta")
        cursor.setPosition(10)
        cursor.setPosition(0, QTextCursor.MoveMode.KeepAnchor)
        editor.setTextCursor(cursor)
        editor.apply_format(size=20, color=0xAA1122, bold=True, underline=True, line_pitch=26)
        before = editor.positioned_runs()
        inline = [(item.text, item.style) for item in before if not item.text.isspace()]
        assert not editor.fits_frame()

        assert editor.shrink_to_frame() and editor.fits_frame()
        assert (editor.textCursor().anchor(), editor.textCursor().position()) == (10, 0)
        after = [
            (item.text, item.style) for item in editor.positioned_runs() if not item.text.isspace()
        ]
        scale = after[0][1].size / inline[0][1].size
        assert 0 < scale < 1
        assert editor.format_state().line_pitch == pytest.approx(26 * scale)
        for (text, old), (actual, shrunk) in zip(inline, after, strict=True):
            assert actual == text and shrunk.size == pytest.approx(old.size * scale)
            assert (shrunk.color, shrunk.bold, shrunk.underline, shrunk.font) == (
                old.color,
                old.bold,
                old.underline,
                old.font,
            )

        editor.document().undo()
        assert editor.positioned_runs() == before
        assert not editor.fits_frame() and not document.is_dirty and not document.can_undo


def test_original_baseline_limit_and_shrink_avoid_a_neighbor_collision(qtbot: QtBot) -> None:
    _, scene = _view(qtbot)
    parent = scene.addRect(0, 0, 360, 280)
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=360, height=280)
        page.insert_text((45, 80), "中文短行", fontname="china-ss", fontsize=16)
        page.insert_text((45, 101), "第二行字", fontname="china-ss", fontsize=16)
        page.insert_text((45, 145), "Protected", fontsize=14)
        contents = pdf.tobytes()
    with PdfDocument.from_bytes(contents) as document:
        block = next(item for item in extract_blocks(document, 0) if item.text.startswith("中文"))
        assert len(block.lines) == 2
        editor = TextBlockEditor(
            block, block.bbox, FontResolver(system_fonts=()), document, 0, parent
        )
        assert editor.fits_frame()
        y = editor.positioned_runs()[0].baseline
        cursor = editor.textCursor()
        cursor.select(QTextCursor.SelectionType.Document)
        cursor.insertText("新增文字用于检查相邻段落碰撞和自动缩小字号")
        assert not editor.fits_frame()
        before = document.render(0, 2).samples
        with pytest.raises(TextEditError, match="覆盖相邻段落"):
            replace_block(document, 0, block, editor.positioned_runs())
        assert document.render(0, 2).samples == before and not document.can_undo

        assert editor.shrink_to_frame() and editor.fits_frame()
        fitted = editor.positioned_runs()
        assert fitted[0].baseline == pytest.approx(y, abs=0.01)
        assert fitted[-1].baseline <= block.lines[-1].baseline + 0.5
        replace_block(document, 0, block, fitted)
        assert document.can_undo and "Protected" in document._pdf[0].get_text()


def test_shrink_keeps_an_impossible_or_composing_draft_intact(qtbot: QtBot) -> None:
    _, scene = _view(qtbot)
    page = scene.addRect(0, 0, 360, 280)
    with PdfDocument.from_bytes(_blank_pdf()) as document:
        editor = TextBlockEditor(
            None, (45, 65, 50, 69), FontResolver(system_fonts=()), document, 0, page
        )
        editor.begin_at(QPointF(45, 65))
        cursor = editor.textCursor()
        cursor.insertText("中文")
        before = editor.format_state()
        assert not editor.fits_frame() and not editor.shrink_to_frame()
        assert editor.format_state() == before and editor.text() == "中文"

        event = QInputMethodEvent("ceshi", [])
        assert scene.sendEvent(editor, event) and editor.composing
        assert not editor.shrink_to_frame()
        assert editor.text() == "中文" and editor.format_state() == before
        assert not document.can_undo and not document.is_dirty


def test_single_wide_glyph_overflows_horizontally_in_a_tall_frame(qtbot: QtBot) -> None:
    _, scene = _view(qtbot)
    page = scene.addRect(0, 0, 360, 280)
    with PdfDocument.from_bytes(_blank_pdf()) as document:
        editor = TextBlockEditor(
            None, (45, 65, 52.2, 160), FontResolver(system_fonts=()), document, 0, page
        )
        cursor = editor.textCursor()
        cursor.insertText("中")
        assert not editor.fits_frame()
        assert editor.shrink_to_frame() and editor.fits_frame()
        assert 6 <= editor.format_state().size <= 8
        assert editor.text() == "中" and not document.is_dirty
