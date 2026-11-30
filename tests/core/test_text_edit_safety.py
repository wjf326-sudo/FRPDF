"""Check rejection paths and the availability of the previous redo branch."""

from __future__ import annotations

from pathlib import Path

import pytest

from frpdf.core import text_edit
from frpdf.core._text_validation import Glyph, Inventory
from frpdf.core.document import PdfDocument
from frpdf.core.pages import rotate
from frpdf.core.text_edit import TextEditError, TextEditSafetyError, delete_block, select_lines
from frpdf.core.text_model import extract_blocks

CORPUS = Path(__file__).resolve().parents[1] / "corpus" / "synthetic"


def test_glyph_verification_requires_the_original_unicode_space() -> None:
    origin = (40.0, 70.0)
    box = (40.0, 56.0, 43.0, 71.0)
    style = ("Helvetica", 13.0, 0, 255)
    actual = Inventory([Glyph(" ", origin, box, style)])
    assert actual.take(Glyph("\xa0", origin, box, style), styled=False) is None
    assert actual.count == 1
    assert actual.take(Glyph(" ", origin, box, style), styled=False) is not None
    assert actual.count == 0


def test_late_text_verification_preserves_redo_branch(monkeypatch: pytest.MonkeyPatch) -> None:
    def report_difference(*args: object) -> bool:
        return False

    with PdfDocument.open(CORPUS / "shared_form_header.pdf") as document:
        rotate(document, (1,), 90)
        assert document.undo() and document.can_redo
        original = [document.render(i, 2).samples for i in range(document.page_count)]
        block = next(
            block for block in extract_blocks(document, 0) if block.text == "SHARED-HEADER"
        )
        original_revision = document.revision(0)
        monkeypatch.setattr(text_edit, "outside_unchanged", report_difference)
        with pytest.raises(TextEditSafetyError, match="像素"):
            delete_block(document, 0, block)
        assert document.revision(0) == original_revision
        assert document.can_redo and not document.can_undo and not document.is_dirty
        assert [document.render(i, 2).samples for i in range(document.page_count)] == original
        refused = next(item for item in extract_blocks(document, 0) if item.id == block.id)
        assert not refused.editable and "校验" in refused.reason
        assert document.redo() and document._pdf[1].rotation == 90


def test_select_complete_paragraph_line_without_erasing_other_lines() -> None:
    with PdfDocument.open(CORPUS / "two_column.pdf") as document:
        left, right = extract_blocks(document, 0)
        selected = select_lines(left, 1, 2)
        before = document._pdf[0].get_text()
        assert selected.text in before and left.lines[0].text in before and right.text in before
        delete_block(document, 0, selected)
        after = document._pdf[0].get_text()
        assert selected.text not in after and left.lines[0].text in after and right.text in after
        with pytest.raises(TextEditError, match="重新选择"):
            delete_block(document, 0, left)
