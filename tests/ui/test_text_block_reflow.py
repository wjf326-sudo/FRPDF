"""Verify that a resized draft reflows source lines and commits as one edit."""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest
from pytestqt.qtbot import QtBot

from frpdf.core.document import PdfDocument
from frpdf.core.text_model import extract_blocks
from frpdf.ui.editor.controller import TextEditingController
from frpdf.ui.viewer.page_view import PageView


def _source(lines: tuple[str, str], font: str, *, neighbor: bool = False) -> PdfDocument:
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=500, height=320)
        page.insert_text((45, 85), lines[0], fontname=font, fontsize=16, color=(1, 0, 0))
        page.insert_text((45, 106), lines[1], fontname=font, fontsize=16, color=(0, 0, 1))
        if neighbor:
            page.insert_text((245, 85), "Protected neighbor", fontsize=14)
        return PdfDocument.from_bytes(pdf.tobytes())


def _controller(qtbot: QtBot, pdf: PdfDocument) -> TextEditingController:
    view = PageView()
    qtbot.addWidget(view, before_close_func=lambda widget: widget.set_document(None))
    controller = TextEditingController(view)
    view.resize(900, 650)
    view.set_document(pdf)
    view.show()
    return controller


@pytest.mark.visual
@pytest.mark.parametrize(
    ("lines", "font", "joined"),
    [
        (("One paragraph", "continues below"), "helv", "One paragraph continues below"),
        (("文本首行", "继续中文"), "china-ss", "文本首行继续中文"),
    ],
)
def test_expanding_reflows_two_source_lines_and_preserves_styles_and_baseline(
    qtbot: QtBot, tmp_path: Path, lines: tuple[str, str], font: str, joined: str
) -> None:
    document = _source(lines, font)
    controller = _controller(qtbot, document)
    (block,) = extract_blocks(document, 0)
    assert block.text == "\n".join(lines)
    y = block.lines[0].baseline
    source = document.render(0, 2).samples
    x0, y0, _, y1 = block.bbox

    assert controller.resize_block(block, block.bbox)
    assert not document.can_undo and controller.editor is None
    with qtbot.waitSignal(controller.document_changed) as update:
        assert controller.resize_block(block, (x0 + 19, y0, 395, y1))
    assert update.args == [0]
    assert controller.editor is None and document.can_undo and not document.can_redo
    (edited,) = extract_blocks(document, 0)
    assert edited.text == joined and len(edited.lines) == 1
    assert edited.lines[0].baseline == pytest.approx(y, abs=0.02)
    assert edited.lines[0].spans[0].chars[0].origin[0] == pytest.approx(x0 + 19, abs=0.02)
    first, last = edited.lines[0].spans[0], edited.lines[0].spans[-1]
    assert (first.size, first.color) == (16, 0xFF0000)
    assert (last.size, last.color) == (16, 0x0000FF)

    resized = document.render(0, 2).samples
    assert document.undo() and not document.can_undo and document.render(0, 2).samples == source
    assert document.redo() and document.render(0, 2).samples == resized
    output = tmp_path / "resized.pdf"
    document.save_as(output)
    with PdfDocument.open(output) as reopened:
        assert reopened._pdf[0].get_text().strip() == joined
        assert reopened.render(0, 2).samples == resized
    controller.view.set_document(None)
    document.close()


def test_resize_rejection_retains_draft_and_allows_escape_without_history(qtbot: QtBot) -> None:
    document = _source(("Paragraph beginning", "paragraph continuation"), "helv", neighbor=True)
    controller = _controller(qtbot, document)
    block = next(item for item in extract_blocks(document, 0) if item.text.startswith("Paragraph"))
    assert len(block.lines) == 2
    before = document.render(0, 2).samples
    x0, y0, _, y1 = block.bbox
    with qtbot.waitSignal(controller.status_message) as failure:
        assert not controller.resize_block(block, (x0, y0, 480, y1))
    assert "覆盖相邻段落" in failure.args[0]
    assert controller.editor is not None and controller._draft_frame is not None
    assert controller.editor.text() == "Paragraph beginning paragraph continuation"
    assert document.render(0, 2).samples == before and not document.can_undo
    controller.cancel()
    assert controller.editor is None and controller._draft_frame is None
    assert not document.is_dirty
    controller.view.set_document(None)
    document.close()


def test_join_preserves_existing_spaces_and_uses_no_extra_spaces_between_han(qtbot: QtBot) -> None:
    document = _source(("Plain first line", "Plain second line"), "helv")
    controller = _controller(qtbot, document)
    controller.open_new(0, (45, 190, 400, 250))
    editor = controller.editor
    assert editor is not None
    editor.setPlainText("Latin \n word\n中文\n段落")
    editor.reflow_source_lines()
    assert editor.text() == "Latin  word 中文段落"
    assert not document.can_undo and not document.is_dirty
    controller.view.set_document(None)
    document.close()
