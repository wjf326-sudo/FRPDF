from __future__ import annotations

from pathlib import Path

import pymupdf as pdf
import pytest
from spikes.blank_redaction_control import micro_sample
from spikes.stroke_redaction import UnsupportedStroke, apply_text_redactions
from spikes.trial_stream import new_stream

INLINE_SAMPLE = Path(__file__).resolve().parents[1] / "tests/corpus/synthetic/inline_image.pdf"


@pytest.mark.visual
def test_helvetica_blank_redaction_keeps_stroke_ink() -> None:
    with pdf.open(stream=micro_sample()) as doc:
        page = doc[0]
        before = page.get_pixmap(dpi=144, annots=False).samples
        page.add_redact_annot((1, 1, 6, 6), fill=False)
        apply_text_redactions(page)
        assert [s["linewidth"] for s in page.get_texttrace() if s["type"] == 1] == [
            pytest.approx(0.3)
        ]
        assert page.get_pixmap(dpi=144, annots=False).samples == before


def _two_pages(show_target: bool) -> bytes:
    """两页共享内容流，画笔由 ExtGState、外层和内层 q/Q 分别设定。"""
    with pdf.open() as doc:
        page = doc.new_page(width=320, height=200)
        page.insert_font(fontname="helv")
        resources = doc.xref_get_key(page.xref, "Resources")[1]
        doc.xref_set_key(
            int(resources.split()[0]),
            "ExtGState",
            "<< /Pen << /Type /ExtGState /LW .42 /ML 3 /LC 1 /LJ 2 /D [[2 1] 0] >> >>",
        )
        data = (
            b"q 1.25 0 0 1.25 2 3 cm /Pen gs /FRPDFStrokeOriginal BMC "
            b"BT /helv 16 Tf 2 Tr 18 125 Td (LEFT) Tj ET "
            b"q .85 w 4 M BT /helv 14 Tf 1 Tr 110 95 Td (RIGHT) Tj ET Q "
            b"10 84 m 140 84 l 170 79 l S "
            + (b"q BT /helv 14 Tf 2 Tr 22 50 Td (REMOVE) Tj ET Q " if show_target else b"")
            + b"10 20 m 48 20 l S EMC Q"
        )
        stream = doc.get_new_xref()
        doc.update_object(stream, "<<>>")
        doc.update_stream(stream, data)
        page.set_contents(stream)
        peer = doc.new_page(width=320, height=200)
        doc.xref_set_key(peer.xref, "Resources", resources)
        peer.set_contents(stream)
        return doc.tobytes()


@pytest.mark.visual
def test_real_deletion_keeps_graphics_scopes_shared_page_and_undo() -> None:
    with pdf.open(stream=_two_pages(True)) as doc, pdf.open(stream=_two_pages(False)) as expected:
        page = doc[0]
        prior = page.get_pixmap(dpi=144).samples
        peer_contents = doc[1].read_contents()
        region = page.search_for("REMOVE")[0]
        doc.journal_enable()
        doc.journal_start_op("删除目标文字")
        try:
            page.add_redact_annot(region, fill=False, cross_out=False)
            assert apply_text_redactions(page)
        finally:
            doc.journal_stop_op()
        assert doc[1].read_contents() == peer_contents
        assert page.get_text().split() == ["LEFT", "RIGHT"]
        assert b"FRPDFStrokeOriginal" in page.read_contents()
        assert page.read_contents().count(b"FRPDFStroke") == 1
        assert page.get_pixmap(dpi=144).samples == expected[0].get_pixmap(dpi=144).samples
        doc.journal_undo()
        assert doc[0].get_pixmap(dpi=144).samples == prior
        doc.journal_redo()
        with pdf.open(stream=doc.tobytes()) as copy:
            with pdf.open(stream=copy.tobytes(garbage=3, deflate=True)) as fresh:
                assert fresh[0].get_text().split() == ["LEFT", "RIGHT"]
                assert (
                    fresh[0].get_pixmap(dpi=144).samples == expected[0].get_pixmap(dpi=144).samples
                )
                assert fresh[1].get_pixmap(dpi=144).samples == prior


def test_no_redactions_leave_stream_untouched() -> None:
    with pdf.open(stream=micro_sample()) as doc:
        page = doc[0]
        page.add_text_annot((20, 20), "备注")
        original = page.get_contents()
        assert not apply_text_redactions(page)
        assert page.get_contents() == original


@pytest.mark.visual
def test_deleting_suffix_within_one_stroked_show_keeps_surviving_prefix() -> None:
    with pdf.open() as doc:
        page = doc.new_page(width=230, height=110)
        page.insert_font(fontname="helv")
        stream = b"q .35 w 1 M BT /helv 22 Tf 2 Tr 25 50 Td [(KEEP DROP)] TJ ET Q"
        page.set_contents(new_stream(doc, stream))
        source = doc.tobytes()
    with pdf.open(stream=source) as doc, pdf.open(stream=source) as expected:
        page = doc[0]
        expected[0].set_contents(new_stream(expected, stream.replace(b" DROP", b"")))
        box = page.search_for("DROP")[0]
        page.add_redact_annot(box, fill=False, cross_out=False)
        assert apply_text_redactions(page)
        assert page.get_text().strip() == "KEEP"
        assert page.get_pixmap(dpi=144).samples == expected[0].get_pixmap(dpi=144).samples
        with pdf.open(stream=doc.tobytes()) as copy:
            copy.subset_fonts()
            output = copy.tobytes(garbage=3, deflate=True, use_objstms=1)
        with pdf.open(stream=output) as saved:
            for xref in range(1, saved.xref_length()):
                data = saved.xref_stream(xref) or b""
                assert b"FRPDFStroke" not in data
                assert b"DROP" not in data


def test_text_that_clips_graphics_is_rejected_before_changing_page() -> None:
    with pdf.open(stream=micro_sample()) as doc:
        page = doc[0]
        page.set_contents(new_stream(doc, page.read_contents().replace(b"2 Tr", b"6 Tr")))
        original = page.get_contents()
        page.add_redact_annot((1, 1, 6, 6), fill=False)
        with pytest.raises(UnsupportedStroke, match="裁剪"):
            apply_text_redactions(page)
        assert page.get_contents() == original
        assert len(list(page.annots(types=[pdf.PDF_ANNOT_REDACT]))) == 1


@pytest.mark.visual
def test_deleting_filled_text_keeps_inline_image() -> None:
    with pdf.open(stream=INLINE_SAMPLE.read_bytes()) as doc:
        page = doc[0]
        info = page.get_image_info(hashes=True)[0]
        area = pdf.Rect(info["bbox"])
        before = page.get_pixmap(clip=area, dpi=144).samples
        box = page.search_for(page.get_text().strip())[0]
        page.add_redact_annot(box, fill=False, cross_out=False)
        assert apply_text_redactions(page)
        assert not page.get_text().strip()
        assert [i["digest"] for i in page.get_image_info(hashes=True)] == [info["digest"]]
        assert page.get_pixmap(clip=area, dpi=144).samples == before


@pytest.mark.parametrize("mode", [b"2", b"7"])
def test_inline_image_with_stroked_or_clipping_text_is_rejected(mode: bytes) -> None:
    with pdf.open(stream=INLINE_SAMPLE.read_bytes()) as doc:
        page = doc[0]
        stream = page.read_contents()
        assert b"0 Tr" in stream
        page.set_contents(new_stream(doc, stream.replace(b"0 Tr", mode + b" Tr", 1)))
        original = page.get_contents()
        page.add_redact_annot((1, 1, 6, 6), fill=False)
        with pytest.raises(UnsupportedStroke):
            apply_text_redactions(page)
        assert page.get_contents() == original
