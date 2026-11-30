"""同文、改字、拒绝破坏邻字及撤销的可复现试验。"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pymupdf as pdf
import pytest
from scripts.noto_cff import normalize_noto
from spikes import text_trial
from spikes.text_trial import TrialFailure, apply_trial, iter_targets

ROOT = Path(__file__).resolve().parents[1]
FONTS = ROOT / "assets" / "fonts"
CORPUS = ROOT / "tests" / "corpus" / "synthetic"


@pytest.mark.visual
@pytest.mark.parametrize(
    "name", ["zh_en_mixed", "shared_form_header", "cropbox_offset", "rotated_90", "table"]
)
def test_same_preserves_every_page(name: str) -> None:
    data = (CORPUS / f"{name}.pdf").read_bytes()
    with pdf.open(stream=data) as doc:
        before = [p.get_pixmap(dpi=144).samples for p in doc]
        target = iter_targets(doc[0])[0]
        outcome = apply_trial(doc, 0, target, "same", FONTS)
        assert outcome.replacement == target.text
        assert outcome.font_source
        with pdf.open(stream=doc.tobytes(garbage=3, deflate=True, use_objstms=1)) as saved:
            assert [p.get_pixmap(dpi=144).samples for p in saved] == before


def test_short_substitution_is_real_and_undoable() -> None:
    with pdf.open(stream=(CORPUS / "zh_serif.pdf").read_bytes()) as doc:
        target = iter_targets(doc[0])[0]
        before = doc[0].get_text()
        outcome = apply_trial(doc, 0, target, "short", FONTS)
        assert outcome.replacement == "改"
        assert target.text not in doc[0].get_text()
        assert outcome.replacement in doc[0].get_text()
        doc.journal_undo()
        assert doc[0].get_text() == before


@pytest.mark.visual
def test_same_rebuilds_stroked_text_after_erasing_every_selected_glyph(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from spikes.blank_redaction_control import micro_sample

    redactions = []
    native_delete = text_trial.apply_text_redactions

    def checked_delete(page: pdf.Page) -> bool:
        result = native_delete(page)
        redactions.append(page.get_text())
        return result

    monkeypatch.setattr(text_trial, "apply_text_redactions", checked_delete)
    with pdf.open(stream=micro_sample()) as doc:
        before = doc[0].get_pixmap(dpi=144).samples
        target = iter_targets(doc[0])[0]
        apply_trial(doc, 0, target, "same", FONTS)
        assert redactions == [""]
        assert doc[0].get_text().strip() == target.text
        assert doc[0].get_pixmap(dpi=144).samples == before


@pytest.mark.visual
def test_deleting_a_character_preserves_neighbor_stroke_through_save_and_undo() -> None:
    from spikes.blank_redaction_control import micro_sample

    with pdf.open(stream=micro_sample()) as fixture:
        fixture[0].insert_text((185, 100), "Z", fontname="helv")
        source = fixture.tobytes()
    with pdf.open(stream=source) as doc:
        page = doc[0]
        target = next(t for t in iter_targets(page) if t.text == "Z")
        clip = pdf.Rect(10, 10, 120, 85)
        before = page.get_pixmap(dpi=144, clip=clip).samples
        apply_trial(doc, 0, target, "short", FONTS)
        assert doc[0].get_text().strip() == "XXX"
        doc.journal_undo()
        assert "Z" in doc[0].get_text()
        doc.journal_redo()
        with pdf.open(stream=doc.tobytes()) as copy:
            copy.subset_fonts()
            output = copy.tobytes(garbage=3, deflate=True, use_objstms=1)
        with pdf.open(stream=output) as saved:
            assert saved[0].get_text().strip() == "XXX"
            assert saved[0].get_pixmap(dpi=144, clip=clip).samples == before


@pytest.mark.visual
def test_short_edit_in_one_shared_form_occurrence_keeps_its_other_uses() -> None:
    with pdf.open() as form, pdf.open() as fixture:
        src = form.new_page(width=160, height=90)
        src.insert_text((8, 26), "INK", fontsize=22, render_mode=2, border_width=0.32 / 22)
        src.insert_text((68, 74), "Z", fontsize=12)
        for count in (2, 1):
            page = fixture.new_page(width=320, height=90)
            for offset in range(count):
                page.show_pdf_page(pdf.Rect(160 * offset, 0, 160 * (offset + 1), 90), form)
        data = fixture.tobytes()
    with pdf.open(stream=data) as doc, pdf.open(stream=data) as original:
        page = doc[0]
        shared = set(x[0] for x in page.get_xobjects()) & {x[0] for x in doc[1].get_xobjects()}
        assert shared
        target = min((t for t in iter_targets(page) if t.text == "Z"), key=lambda t: t.bbox.x0)
        before = original[0].get_pixmap(dpi=144)
        # Z 独占这块纯白背景，其余可见内容（含两个 INK 和另一个 Z）必须逐像素一致。
        before.set_rect((target.bbox * pdf.Matrix(2, 2)).irect, (255, 255, 255))
        peer = original[1].get_pixmap(dpi=144).samples
        apply_trial(doc, 0, target, "short", FONTS)
        assert len(doc[0].search_for("Z")) == 1
        assert doc[0].search_for("Z")[0].x0 > 160
        assert doc[0].get_pixmap(dpi=144).samples == before.samples
        assert doc[1].get_pixmap(dpi=144).samples == peer
        assert all(doc.xref_stream(xref) == original.xref_stream(xref) for xref in shared)
        doc.journal_undo()
        assert doc[0].get_pixmap(dpi=144).samples == original[0].get_pixmap(dpi=144).samples
        doc.journal_redo()
        with pdf.open(stream=doc.tobytes()) as copy:
            copy.subset_fonts()
            saved = copy.tobytes(garbage=3, deflate=True, use_objstms=1)
        with pdf.open(stream=saved) as reopened:
            assert reopened[0].get_pixmap(dpi=144).samples == before.samples
            assert reopened[1].get_pixmap(dpi=144).samples == peer


def test_collision_rolls_back_to_original() -> None:
    with pdf.open(stream=(CORPUS / "table.pdf").read_bytes()) as doc:
        before = doc[0].get_pixmap().samples
        target = iter_targets(doc[0])[0]
        with pytest.raises(TrialFailure, match="新文字覆盖"):
            apply_trial(doc, 0, target, "long", FONTS)
        assert doc[0].get_pixmap().samples == before


def test_preexisting_redaction_is_preserved() -> None:
    with pdf.open(stream=(CORPUS / "zh_sans.pdf").read_bytes()) as doc:
        page = doc[0]
        target = iter_targets(page)[0]
        page.add_redact_annot((0, 0, 20, 20))
        with pytest.raises(TrialFailure, match="已有"):
            apply_trial(doc, 0, target, "short", FONTS)
        assert len(list(page.annots())) == 1


def test_cropbox_external_text_survives_edit_and_reopen() -> None:
    with pdf.open(stream=(CORPUS / "cropbox_offset.pdf").read_bytes()) as doc:
        target = iter_targets(doc[0])[0]
        outside = [g for g in target.page_glyphs if g.start[1] > doc[0].rect.height]
        assert "".join(g.char for g in outside) == "OUTSIDE-CROP"
        apply_trial(doc, 0, target, "short", FONTS)
        with pdf.open(stream=doc.tobytes()) as saved:
            new = iter_targets(saved[0])[0].page_glyphs
            assert [g for g in new if g.start[1] > saved[0].rect.height] == outside


def test_replacement_preserves_space_and_compatibility_ideographs() -> None:
    with pdf.open(stream=(CORPUS / "zh_sans.pdf").read_bytes()) as doc:
        target = iter_targets(doc[0])[0]
        for mode in ("mixed", "long"):
            # 移开第二段的样本另建一页，给长文字留足空间。
            with pdf.open() as working:
                page = working.new_page()
                font = pdf.Font(
                    fontbuffer=normalize_noto((FONTS / "NotoSansSC-Regular.otf").read_bytes())
                )
                writer = pdf.TextWriter(page.rect)
                writer.append((30, 60), target.text, font=font, fontsize=12)
                writer.write_text(page)
                result = apply_trial(working, 0, iter_targets(page)[0], mode, FONTS)
                with pdf.open(stream=working.tobytes()) as saved:
                    assert saved[0].get_text().replace("\n", "") == result.replacement
                if mode == "long":
                    assert result.lines > 1


@pytest.mark.visual
def test_extractable_invisible_replacement_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    original_write = text_trial._write

    def white_ink(page: pdf.Page, placed: list[text_trial.Placed]) -> None:
        original_write(page, [replace(p, style=replace(p.style, color=0xFFFFFF)) for p in placed])

    monkeypatch.setattr(text_trial, "_write", white_ink)
    with pdf.open(stream=(CORPUS / "zh_sans.pdf").read_bytes()) as doc:
        page = doc[0]
        old_text = page.get_text()
        with pytest.raises(TrialFailure, match="可见墨迹"):
            apply_trial(doc, 0, iter_targets(page)[0], "short", FONTS)
        assert doc[0].get_text() == old_text
