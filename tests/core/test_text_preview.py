"""Verify text-erased preview page pixels without touching the live PDF."""

from pathlib import Path

import pymupdf
import pytest

from frpdf.core import text_edit
from frpdf.core.document import PdfDocument
from frpdf.core.pages import rotate
from frpdf.core.text_edit import (
    TextEditError,
    TextEditSafetyError,
    delete_block,
    render_edit_background,
    select_lines,
)
from frpdf.core.text_model import extract_blocks

CORPUS = Path(__file__).resolve().parents[1] / "corpus" / "synthetic"


@pytest.mark.visual
def test_preview_of_shared_form_keeps_both_live_pages_and_redo_unchanged() -> None:
    source = CORPUS / "shared_form_header.pdf"
    original = source.read_bytes()
    with PdfDocument.open(source) as document, PdfDocument.from_bytes(original) as erased:
        assert rotate(document, (1,), 90) and document.undo() and document.can_redo
        source_page = document._pdf[0]
        shared = {ref[0] for ref in source_page.get_xobjects()} & {
            ref[0] for ref in document._pdf[1].get_xobjects()
        }
        assert shared
        live_forms = {xref: document._pdf.xref_stream_raw(xref) for xref in shared}
        before = [document.render(i, 2) for i in range(document.page_count)]
        revision, journal = document.revision(0), document._pdf.journal_position()

        selected = next(b for b in extract_blocks(document, 0) if b.text == "SHARED-HEADER")
        scratch_selected = next(b for b in extract_blocks(erased, 0) if b.id == selected.id)
        delete_block(erased, 0, scratch_selected)
        preview = render_edit_background(document, 0, selected, 2)

        assert preview == erased.render(0, 2) != before[0]
        assert erased.render(1, 2) == before[1]
        assert [document.render(i, 2) for i in range(document.page_count)] == before
        assert all(document._pdf.xref_stream_raw(xref) == raw for xref, raw in live_forms.items())
        assert document.revision(0) == revision and document._pdf.journal_position() == journal
        assert not document.is_dirty and document.can_redo and document.redo()
        assert document._pdf[1].rotation == 90
    assert source.read_bytes() == original


@pytest.mark.visual
@pytest.mark.parametrize("fixture", ["cropbox_offset", "text_over_image", "two_column"])
def test_preview_matches_staged_true_deletion_at_noninteger_scale(fixture: str) -> None:
    source = CORPUS / f"{fixture}.pdf"
    with PdfDocument.open(source) as live, PdfDocument.open(source) as erased:
        scale = 1.35
        before = live.render(0, scale)
        block = next(block for block in extract_blocks(live, 0) if block.editable)
        candidate = next(item for item in extract_blocks(erased, 0) if item.id == block.id)
        if fixture == "two_column":
            block = select_lines(block, 1, 2)
            candidate = select_lines(candidate, 1, 2)
        delete_block(erased, 0, candidate)
        preview = render_edit_background(live, 0, block, scale)

        assert preview == erased.render(0, scale) != before
        assert (preview.width, preview.height, preview.stride) == (
            before.width,
            before.height,
            before.stride,
        )
        assert live.render(0, scale) == before and not live.is_dirty and not live.can_undo


def _two_target_fixture(*, overlap: bool = False, widget: str | None = None) -> bytes:
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=230, height=230)
        page.insert_text((25, 45), "Target", fontsize=16)
        if overlap:
            page.insert_text((50, 51), "Neighbor", fontsize=16)
        if widget is not None:
            field = pymupdf.Widget()
            field.field_name = "visible-field"
            field.rect = pymupdf.Rect(25, 105, 145, 145)
            if widget == "signature":
                field.field_type = pymupdf.PDF_WIDGET_TYPE_SIGNATURE
                annotation = page.add_widget(field)
                pdf.xref_set_key(annotation.xref, "AP", "null")
            else:
                field.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
                field.field_value = "Keep this field"
                field.fill_color = (1, 0.5, 0.5)
                page.add_widget(field)
        return pdf.tobytes()


@pytest.mark.parametrize(
    ("variant", "reason"),
    [("overlap", "相邻文字"), ("widget", "副本的显示与原页面不一致")],
)
def test_preview_declines_when_neighbors_or_form_appearance_would_be_lost(
    variant: str, reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    if variant == "widget":
        copy_page = text_edit._copy_preview_page_with_group

        def omit_widgets(
            scratch: pymupdf.Document, source: pymupdf.Page, *, widgets: bool
        ) -> pymupdf.Page:
            return copy_page(scratch, source, widgets=False)

        monkeypatch.setattr(text_edit, "_copy_preview_page_with_group", omit_widgets)
    with PdfDocument.from_bytes(
        _two_target_fixture(
            overlap=variant == "overlap", widget="text" if variant == "widget" else None
        )
    ) as document:
        before = document.render(0, 2)
        selected = next(b for b in extract_blocks(document, 0) if b.text == "Target")
        assert selected.editable
        with pytest.raises(TextEditSafetyError, match=reason):
            render_edit_background(document, 0, selected, 2)
        assert document.render(0, 2) == before
        assert not document.is_dirty and not document.can_undo and not document.can_redo


@pytest.mark.parametrize("point", [(42, 12), (42, 85), (8, 40), (178, 40)])
def test_preview_declines_raster_damage_on_each_side_of_text(
    point: tuple[int, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    erase = text_edit._erase

    def damage_after_erase(page: pymupdf.Page, block: text_edit.TextBlock) -> pymupdf.Page:
        result = erase(page, block)
        x, y = point
        result.draw_rect((x, y, x + 1, y + 1), color=None, fill=(1, 1, 0.98))
        return result

    monkeypatch.setattr(text_edit, "_erase", damage_after_erase)
    with PdfDocument.from_bytes(_two_target_fixture()) as document:
        before = document.render(0, 2)
        selected = extract_blocks(document, 0)[0]
        with pytest.raises(TextEditSafetyError, match="范围外"):
            render_edit_background(document, 0, selected, 2)
        assert document.render(0, 2) == before
        assert not document.is_dirty and not document.can_undo


@pytest.mark.visual
@pytest.mark.parametrize("widget", ["text", "signature"])
def test_visible_form_is_preserved_on_a_detached_edit_preview(widget: str) -> None:
    data = _two_target_fixture(widget=widget)
    with PdfDocument.from_bytes(data) as live, PdfDocument.from_bytes(data) as erased:
        before = live.render(0, 2)
        (field,) = live._pdf[0].widgets()
        original = live._pdf.xref_object(field.xref)
        if widget == "signature":
            assert not live.has_signatures
            assert any(
                row["chars"] and pymupdf.Rect(row["bbox"]).intersects(field.rect)
                for row in live._pdf[0].get_texttrace()
            )
        block = next(item for item in extract_blocks(live, 0) if item.text == "Target")
        target = next(item for item in extract_blocks(erased, 0) if item.text == "Target")
        delete_block(erased, 0, target)
        assert render_edit_background(live, 0, block, 2) == erased.render(0, 2) != before
        assert live.render(0, 2) == before
        assert live._pdf.xref_object(field.xref) == original
        assert not live.is_dirty and not live.can_undo and not live.can_redo


def test_preview_respects_readonly_pdf_without_entering_a_journal_operation() -> None:
    with pymupdf.open(stream=_two_target_fixture()) as source:
        data = source.tobytes(
            encryption=pymupdf.PDF_ENCRYPT_AES_256,
            owner_pw="owner-test",
            user_pw="reader-test",
            permissions=pymupdf.PDF_PERM_PRINT,
        )
    with PdfDocument.from_bytes(data, "reader-test") as document:
        selected = extract_blocks(document, 0)[0]
        assert document.is_read_only and not selected.editable
        state = document._pdf.journal_position()
        with pytest.raises(TextEditError, match="只读"):
            render_edit_background(document, 0, selected, 1)
        assert document._pdf.journal_position() == state and not document.is_dirty


@pytest.mark.visual
def test_preview_keeps_page_transparency_group_and_color_blending() -> None:
    with pymupdf.open() as original:
        page = original.new_page(width=220, height=160)
        page.draw_rect((6, 6, 210, 140), color=None, fill=(0.23, 0.42, 0.13), fill_opacity=0.66)
        page.draw_rect((12, 10, 210, 80), color=None, fill=(0.46, 0.55, 0.77), fill_opacity=0.36)
        page.draw_rect((12, 10, 190, 110), color=None, fill=(0.81, 0.67, 0.14), fill_opacity=0.21)
        page.insert_text((30, 34), "Edit foreground", fontsize=16)
        original.xref_set_key(
            page.xref, "Group", "<< /Type /Group /S /Transparency /CS /DeviceRGB >>"
        )
        data = original.tobytes()

    with PdfDocument.from_bytes(data) as live, PdfDocument.from_bytes(data) as erased:
        before = live.render(0, 2)
        selected = extract_blocks(live, 0)[0]
        delete_block(erased, 0, extract_blocks(erased, 0)[0])
        assert render_edit_background(live, 0, selected, 2) == erased.render(0, 2) != before
        assert live.render(0, 2) == before and not live.can_undo and not live.is_dirty
