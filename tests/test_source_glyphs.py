"""原字形回写要能重建受变换的笔画，且仅重建选中的文字。"""

from __future__ import annotations

from dataclasses import replace

import pymupdf as pdf
import pytest
from spikes.stroke_redaction import apply_text_redactions
from spikes.text_trial import iter_targets
from spikes.trial_stream import new_stream


def _form_page() -> pdf.Document:
    with pdf.open() as form:
        src = form.new_page(width=240, height=120)
        src.insert_font(fontname="helv")
        src.set_contents(
            new_stream(
                form,
                b"q .38 w 1 M .3 .1 .6 RG .8 .1 .1 rg BT /helv 18 Tf "
                b"2 Tr 123 Tz 1 0 .12 1 20 80 Tm (TEST) Tj ET Q "
                b"BT /helv 16 Tf 22 25 Td (KEEP) Tj ET",
            )
        )
        doc = pdf.open()
        page = doc.new_page(width=340, height=190)
        page.show_pdf_page(pdf.Rect(5, 3, 331, 183), form, 0, keep_proportion=False)
        return doc


@pytest.mark.visual
def test_recreate_transformed_source_glyphs_after_real_deletion() -> None:
    from spikes.source_glyphs import capture_source_glyphs, write_source_glyphs

    with _form_page() as doc:
        page = doc[0]
        target = next(t for t in iter_targets(page) if t.text == "TEST")
        glyphs = [g for row in target.rows for g in row.glyphs]
        before = page.get_pixmap(dpi=144).samples
        original = page.get_contents()
        plan = capture_source_glyphs(page, glyphs)
        assert plan is not None
        doc.journal_enable()
        doc.journal_start_op("涂销后按字形回写")
        try:
            page.add_redact_annot(target.bbox, fill=False)
            assert apply_text_redactions(page)
            assert page.get_text().strip() == "KEEP"
            write_source_glyphs(page, plan)
        finally:
            doc.journal_stop_op()
        assert sorted(page.get_text().split()) == ["KEEP", "TEST"]
        assert page.get_pixmap(dpi=144).samples == before
        assert page.get_contents() != original
        doc.journal_undo()
        assert doc[0].get_contents() == original


@pytest.mark.visual
def test_recreate_only_selected_characters_under_a_rectangular_clip() -> None:
    from spikes.source_glyphs import capture_source_glyphs, write_source_glyphs

    with pdf.open() as doc:
        page = doc.new_page(width=200, height=100)
        page.insert_font(fontname="helv")
        page.set_contents(
            new_stream(doc, b"q 10 25 180 12 re W n BT /helv 25 Tf 15 22 Td (ABC) Tj ET Q")
        )
        target = iter_targets(page)[0]
        glyphs = target.rows[0].glyphs
        assert "".join(g.char for g in glyphs) == "ABC"
        before = page.get_pixmap(dpi=144).samples
        run = capture_source_glyphs(page, glyphs[-1:])
        assert run is not None
        page.add_redact_annot(pdf.Rect(glyphs[-1].box) + (2, 2, -2, -2), fill=False)
        assert apply_text_redactions(page)
        assert page.get_text().strip() == "AB"
        write_source_glyphs(page, run)
        assert page.get_text().strip() == "ABC"
        assert page.get_pixmap(dpi=144).samples == before


@pytest.mark.parametrize(
    "content",
    [
        b"BT /helv 18 Tf 20 50 Td (A) Tj 1 0 0 1 20 50 Tm (A) Tj ET",
        b"q 20 80 m 50 50 l 10 10 l h W n BT /helv 18 Tf 20 50 Td (A) Tj ET Q",
    ],
)
def test_ambiguous_overprint_and_nonrectangular_clip_do_not_use_source_run(content: bytes) -> None:
    from spikes.source_glyphs import capture_source_glyphs

    with pdf.open() as doc:
        page = doc.new_page(width=140, height=100)
        page.insert_font(fontname="helv")
        page.set_contents(new_stream(doc, content))
        glyph = iter_targets(page)[0].rows[0].glyphs[0]
        assert capture_source_glyphs(page, [glyph]) is None


def test_same_name_but_different_pdf_font_object_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from spikes.source_glyphs import capture_source_glyphs

    with pdf.open() as doc:
        page = doc.new_page(width=180, height=90)
        page.insert_text((20, 30), "A", fontname="helv")
        other = page.insert_font(fontname="tiro")
        glyph = iter_targets(page)[0].rows[0].glyphs[0]
        # 名称可对上，但候选字典实际加载到另一字面。
        monkeypatch.setattr(
            page,
            "get_fonts",
            lambda **kwargs: [(other, "n/a", "Type1", "Helvetica", "tiro", "WinAnsiEncoding", 0)],
        )
        assert capture_source_glyphs(page, [glyph]) is None


def test_fill_and_stroke_with_different_clips_cannot_be_combined() -> None:
    from spikes.source_glyphs import capture_source_glyphs, index_source_glyphs

    with _form_page() as doc:
        page = doc[0]
        glyph = next(t for t in iter_targets(page) if t.text == "TEST").rows[0].glyphs[0]
        index = index_source_glyphs(page)
        key = (glyph.char, *(round(v, 3) for v in glyph.start))
        stroke = index.paints[key][1]
        assert stroke is not None
        index.paints[key][1] = replace(stroke, clip=(1, 1, 3, 3))
        assert capture_source_glyphs(page, [glyph], index) is None
