"""Verify private text drawing and real redaction with shared PDF objects."""

from dataclasses import dataclass
from pathlib import Path

import pymupdf
import pytest

from frpdf.core._source_glyphs import (
    SourceIndex,
    _Font,
    _GlyphDevice,
    _key,
    capture_source_glyphs,
    index_source_glyphs,
    write_source_glyphs,
)
from frpdf.core._stroke_redaction import apply_text_redactions
from frpdf.core._text_stream import append_donor_page, new_stream
from frpdf.core.document import PdfDocument
from frpdf.core.text_edit import rewrite_block
from frpdf.core.text_model import extract_blocks


def _shared_page_contents() -> tuple[bytes, tuple[int, ...]]:
    with pymupdf.open() as pdf, pymupdf.open() as form:
        form.new_page(width=125, height=30).insert_text((8, 20), "Existing Form")
        page = pdf.new_page(width=300, height=360)
        page.set_cropbox(pymupdf.Rect(24, 36, 274, 336))
        page.show_pdf_page(pymupdf.Rect(10, 12, 135, 42), form)
        page.insert_text((28, 60), "Shared source text")
        page.insert_link(
            {
                "kind": pymupdf.LINK_URI,
                "from": pymupdf.Rect(7, 7, 28, 20),
                "uri": "https://example.invalid/",
            }
        )
        contents_id = pdf.get_new_xref()
        members = page.get_contents()
        pdf.update_object(contents_id, "[" + " ".join(f"{xref} 0 R" for xref in members) + "]")
        pdf.xref_set_key(page.xref, "Contents", f"{contents_id} 0 R")
        resources = pdf.xref_get_key(page.xref, "Resources")[1]
        resources_id = int(resources.split()[0])
        xobjects_id = pdf.get_new_xref()
        pdf.update_object(xobjects_id, pdf.xref_get_key(resources_id, "XObject")[1])
        pdf.xref_set_key(resources_id, "XObject", f"{xobjects_id} 0 R")
        form_ids = [entry[0] for entry in page.get_xobjects()]
        peer = pdf.new_page(width=300, height=360)
        peer.set_cropbox(pymupdf.Rect(24, 36, 274, 336))
        pdf.xref_set_key(peer.xref, "Contents", f"{contents_id} 0 R")
        pdf.xref_set_key(peer.xref, "Resources", resources)
        return pdf.tobytes(), tuple([contents_id, resources_id, xobjects_id, *members, *form_ids])


def _shared_objects(
    pdf: pymupdf.Document, xrefs: tuple[int, ...]
) -> list[tuple[str, bytes | None]]:
    return [(pdf.xref_object(xref), pdf.xref_stream_raw(xref)) for xref in xrefs]


def _drawn(page: pymupdf.Page) -> tuple[str, bytes]:
    return page.get_text(), page.get_pixmap(dpi=144).samples


@pytest.mark.visual
def test_donor_graft_keeps_shared_contents_resources_and_links_private(tmp_path: Path) -> None:
    data, xrefs = _shared_page_contents()
    with PdfDocument.from_bytes(data) as doc, pymupdf.open() as donor_doc:
        original, peer = [_drawn(page) for page in doc._pdf]
        old_links = doc._pdf[0].get_links()
        shared = _shared_objects(doc._pdf, xrefs)
        donor = donor_doc.new_page(width=250, height=300)
        font = pymupdf.Font("hebo")
        writer = pymupdf.TextWriter(donor.rect)
        writer.append((65, 140), "Private added text", font=font, fontsize=11)
        writer.write_text(donor)

        with doc.operation("Add isolated text"):
            append_donor_page(doc._pdf[0], donor)

        assert _shared_objects(doc._pdf, xrefs) == shared
        assert _drawn(doc._pdf[1]) == peer
        assert doc._pdf[0].get_links() == old_links
        assert doc._pdf[0].get_text() == original[0] + "Private added text\n"
        assert tuple(doc._pdf[0].search_for("Private added text")[0]) == pytest.approx(
            tuple(donor.search_for("Private added text")[0]), abs=0.01
        )
        changed = _drawn(doc._pdf[0])
        assert doc.undo() and _drawn(doc._pdf[0]) == original
        assert doc.redo() and _drawn(doc._pdf[0]) == changed

        output = doc.save_as(tmp_path / "donor result.pdf")
        with pymupdf.open(output) as reopened:
            assert not reopened.is_repaired
            assert [_drawn(page) for page in reopened] == [changed, peer]


@pytest.mark.visual
def test_redaction_keeps_the_shared_contents_array_and_peer_page() -> None:
    data, xrefs = _shared_page_contents()
    with PdfDocument.from_bytes(data) as doc:
        original, peer = [_drawn(page) for page in doc._pdf]
        shared = _shared_objects(doc._pdf, xrefs)
        with doc.operation("Delete local text"):
            page = doc._pdf[0]
            page.add_redact_annot(page.search_for("Shared source text")[0], fill=False)
            assert apply_text_redactions(page)

        assert "Shared source text" not in doc._pdf[0].get_text()
        assert "Existing Form" in doc._pdf[0].get_text()
        assert _drawn(doc._pdf[1]) == peer
        assert _shared_objects(doc._pdf, xrefs) == shared
        assert doc.undo() and _drawn(doc._pdf[0]) == original
        assert doc.redo() and "Shared source text" not in doc._pdf[0].get_text()


@dataclass(frozen=True)
class _Glyph:
    char: str
    start: tuple[float, float]


@pytest.mark.visual
def test_source_glyph_replay_moves_original_stroke_by_display_delta() -> None:
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=300, height=360)
        page.set_cropbox(pymupdf.Rect(25, 35, 275, 335))
        page.insert_text((30, 90), "MOVE", fontsize=16, render_mode=2, border_width=0.4 / 16)
        source = pdf.tobytes()
    with PdfDocument.from_bytes(source) as doc, pymupdf.open() as expected:
        offset = (37, -29)
        reference = expected.new_page(width=300, height=360)
        reference.set_cropbox(pymupdf.Rect(25, 35, 275, 335))
        reference.insert_text((67, 61), "MOVE", fontsize=16, render_mode=2, border_width=0.4 / 16)
        baseline = _drawn(doc._pdf[0])
        with doc.operation("Move stroked source text"):
            page = doc._pdf[0]
            chars = page.get_text("rawdict")["blocks"][0]["lines"][0]["spans"][0]["chars"]
            run = capture_source_glyphs(page, [_Glyph(char["c"], char["origin"]) for char in chars])
            assert run is not None
            page.add_redact_annot(page.search_for("MOVE")[0], fill=False)
            assert apply_text_redactions(page) and not page.get_text().strip()
            write_source_glyphs(page, run, delta=offset)

        assert _drawn(doc._pdf[0]) == _drawn(reference)
        assert doc.undo() and _drawn(doc._pdf[0]) == baseline
        assert doc.redo() and _drawn(doc._pdf[0]) == _drawn(reference)


@pytest.mark.visual
@pytest.mark.parametrize("sample", ["zh_en_mixed", "zh_sans", "text_over_image"])
def test_source_font_descriptor_pointer_recovers_type0_aliases(sample: str) -> None:
    corpus = Path(__file__).resolve().parents[1] / "corpus" / "synthetic"
    data = (corpus / f"{sample}.pdf").read_bytes()
    with PdfDocument.from_bytes(data) as doc:
        baseline = _drawn(doc._pdf[0])
        with doc.operation("Replay font descriptor aliases"):
            page = doc._pdf[0]
            blocks = page.get_text("rawdict", flags=pymupdf.TEXTFLAGS_RAWDICT)["blocks"]
            glyphs = [
                _Glyph(char["c"], char["origin"])
                for block in blocks
                for line in block.get("lines", ())
                for span in line["spans"]
                for char in span["chars"]
                if not char.get("synthetic")
            ]
            run = capture_source_glyphs(page, glyphs)
            assert run is not None
            for line in baseline[0].splitlines():
                for rect in page.search_for(line):
                    page.add_redact_annot(rect, fill=False)
            assert apply_text_redactions(page) and not page.get_text().strip()
            write_source_glyphs(page, run)

        assert _drawn(doc._pdf[0]) == baseline


@pytest.mark.visual
@pytest.mark.parametrize("font_name", ["china-ss", "china-ts"])
def test_source_replay_proves_predefined_cjk_cmap_codes(font_name: str) -> None:
    text = "中文測試軟體"
    with pymupdf.open() as original:
        original.new_page().insert_text((50, 65), text, fontname=font_name)
        source = original.tobytes()
    with PdfDocument.from_bytes(source) as doc:
        baseline = _drawn(doc._pdf[0])
        with doc.operation("Replay CJK CMap"):
            page = doc._pdf[0]
            span = page.get_text("rawdict")["blocks"][0]["lines"][0]["spans"][0]
            run = capture_source_glyphs(
                page, [_Glyph(char["c"], char["origin"]) for char in span["chars"]]
            )
            assert run is not None
            page.add_redact_annot(page.search_for(text)[0], fill=False)
            assert apply_text_redactions(page) and not page.get_text().strip()
            write_source_glyphs(page, run)

        assert _drawn(doc._pdf[0]) == baseline


def _soft_mask_fixture() -> bytes:
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=250, height=180)
        page.insert_font(fontname="helv")
        resources = int(pdf.xref_get_key(page.xref, "Resources")[1].split()[0])
        mask = pdf.get_new_xref()
        pdf.update_object(
            mask,
            "<< /Type /XObject /Subtype /Form /BBox [0 0 250 180] "
            "/Group << /S /Transparency /CS /DeviceGray >> /Resources << >> >>",
        )
        pdf.update_stream(mask, b"0.65 g 0 0 250 180 re f")
        pdf.xref_set_key(
            resources,
            "ExtGState",
            f"<< /LocalMask << /SMask << /S /Luminosity /G {mask} 0 R >> >> >>",
        )

        procedure = new_stream(pdf, b"600 0 0 0 600 700 d1 0 0 500 650 re f")
        type3 = pdf.get_new_xref()
        pdf.update_object(
            type3,
            "<< /Type /Font /Subtype /Type3 /FontBBox [0 0 600 800] "
            "/FontMatrix [.001 0 0 .001 0 0] /FirstChar 65 /LastChar 65 /Widths [600] "
            "/Encoding << /Type /Encoding /Differences [65 /A] >> "
            f"/CharProcs << /A {procedure} 0 R >> /Resources << >> >>",
        )
        pdf.xref_set_key(resources, "Font/TypeThree", f"{type3} 0 R")
        page.set_contents(
            new_stream(
                pdf,
                b"BT /helv 12 Tf 25 150 Td (Before mask) Tj ET\n"
                b"q /LocalMask gs BT /helv 12 Tf 25 110 Td (Under mask) Tj ET Q\n"
                b"BT /helv 12 Tf 25 65 Td (After mask) Tj ET\n"
                b"BT /TypeThree 12 Tf 25 30 Td (A) Tj ET\n",
            )
        )
        return pdf.tobytes()


@pytest.mark.visual
def test_source_replay_resumes_outside_closed_soft_mask_and_skips_type3(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempted_type3 = []
    load_font = _GlyphDevice._load_font

    def watch_type3(device: _GlyphDevice, font: _Font) -> pymupdf.mupdf.pdf_font_desc:
        if font.kind == "Type3":
            attempted_type3.append(font.xref)
            raise ValueError("Unsafe native Type3 descriptor load")
        return load_font(device, font)

    monkeypatch.setattr(_GlyphDevice, "_load_font", watch_type3)
    with PdfDocument.from_bytes(_soft_mask_fixture()) as doc:
        page = doc._pdf[0]
        before = page.get_pixmap(dpi=144).samples
        spans = {}
        for block in page.get_text("rawdict")["blocks"]:
            for line in block.get("lines", ()):
                for span in line["spans"]:
                    glyphs = [_Glyph(char["c"], char["origin"]) for char in span["chars"]]
                    spans["".join(glyph.char for glyph in glyphs)] = glyphs
        assert capture_source_glyphs(page, spans["Before mask"]) is not None
        assert capture_source_glyphs(page, spans["Under mask"]) is None
        assert capture_source_glyphs(page, spans["A"]) is None

        with doc.operation("Replay outside soft mask"):
            page = doc._pdf[0]
            run = capture_source_glyphs(page, spans["After mask"])
            assert run is not None
            page.add_redact_annot(page.search_for("After mask")[0], fill=False)
            assert apply_text_redactions(page)
            assert "After mask" not in page.get_text()
            write_source_glyphs(page, run)

        assert not attempted_type3
        assert doc._pdf[0].get_pixmap(dpi=144).samples == before


@pytest.mark.visual
def test_source_replay_preserves_nbsp_when_the_device_labels_it_ascii_space() -> None:
    text = "A\u00a0B"
    with pymupdf.open() as original:
        page = original.new_page()
        font = pymupdf.Font("helv")
        writer = pymupdf.TextWriter(page.rect)
        writer.append((25, 80), text, font=font)
        writer.write_text(page)
        source = original.tobytes()
    with PdfDocument.from_bytes(source) as doc:
        baseline = _drawn(doc._pdf[0])
        assert baseline[0] == text + "\n"
        with doc.operation("Preserve extracted NBSP"):
            page = doc._pdf[0]
            row = page.get_text("rawdict")["blocks"][0]["lines"][0]["spans"][0]["chars"]
            glyphs = [_Glyph(char["c"], char["origin"]) for char in row]
            index = index_source_glyphs(page)
            x, y = _key(glyphs[1].char, *glyphs[1].start)[1:]
            # Model the engine's ASCII paint label at a location extracted as
            # NBSP. Retain the original PDF byte code attached to that paint.
            paints = index.paints.pop(("\u00a0", x, y))
            index.paints[(" ", x, y)] = paints
            ambiguous = SourceIndex({**index.paints, ("X", x, y): paints})
            assert capture_source_glyphs(page, glyphs, ambiguous) is None
            assert capture_source_glyphs(page, [_Glyph("\u3000", glyphs[1].start)], index) is None
            run = capture_source_glyphs(page, glyphs, index)
            assert run is not None
            page.add_redact_annot(page.search_for(text)[0], fill=False)
            assert apply_text_redactions(page) and not page.get_text().strip()
            write_source_glyphs(page, run)

        assert _drawn(doc._pdf[0]) == baseline


_CURVE_PATH = b"18 30 m 105 30 l 123 30 123 49 123 70 c 123 111 l 94 161 20 159 18 111 c h"


def _curved_source(clip: bytes) -> bytes:
    with pymupdf.open() as original:
        page = original.new_page(width=200, height=170)
        page.insert_font(fontname="helv")
        text = b"BT /helv 22 Tf 12 126 Td (Curve clips me) Tj ET Q"
        page.set_contents(new_stream(original, b"q " + clip + b" " + text))
        return original.tobytes()


def _raw_glyphs(page: pymupdf.Page) -> list[_Glyph]:
    return [
        _Glyph(char["c"], char["origin"])
        for block in page.get_text("rawdict")["blocks"]
        for line in block.get("lines", ())
        for span in line["spans"]
        for char in span["chars"]
        if not char.get("synthetic")
    ]


@pytest.mark.visual
@pytest.mark.parametrize("mode", [b"W n", b"W* n"])
def test_source_replays_the_original_curve_clip_only_at_the_same_position(mode: bytes) -> None:
    with PdfDocument.from_bytes(_curved_source(_CURVE_PATH + b" " + mode)) as doc:
        page = doc._pdf[0]
        before = _drawn(page)
        with pymupdf.open(stream=_curved_source(b"")) as unclipped:
            assert _drawn(unclipped[0])[1] != before[1]
        chars = _raw_glyphs(page)
        assert chars
        run = capture_source_glyphs(page, chars)
        assert run is not None and run.has_nonrectangular_clip
        contents = page.get_contents()
        with pytest.raises(RuntimeError, match="非矩形裁剪"):
            write_source_glyphs(page, run, delta=(12, -4))
        assert page.get_contents() == contents

        rewrite_block(doc, 0, extract_blocks(doc, 0)[0])

        assert _drawn(doc._pdf[0]) == before


@pytest.mark.parametrize("kind", ["compound", "oversized", "nested"])
def test_source_refuses_uncertain_or_oversized_curve_clips(kind: str) -> None:
    if kind == "compound":
        clip = _CURVE_PATH + b" 70 80 m 80 94 92 94 104 80 c 90 70 l h W* n"
    elif kind == "nested":
        clip = _CURVE_PATH + b" W n " + _CURVE_PATH + b" W* n"
    else:
        edges = b" 19 29 l 20 30 l" * 70
        clip = _CURVE_PATH.replace(b"18 30 m", b"18 30 m" + edges, 1) + b" W n"
    with pymupdf.open(stream=_curved_source(clip)) as original:
        chars = _raw_glyphs(original[0])
        assert chars
        assert capture_source_glyphs(original[0], chars) is None
