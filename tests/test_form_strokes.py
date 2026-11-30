"""跨页共享的嵌套 Form 涂销。"""

import pymupdf as pdf
import pytest
from spikes.stroke_redaction import UnsupportedStroke, _rewrite_forms, apply_text_redactions
from spikes.trial_stream import new_stream


def shared_forms() -> bytes:
    with pdf.open() as source, pdf.open() as dest:
        leaf = source.new_page(width=170, height=70)
        leaf.insert_font(fontname="helv")
        leaf.set_contents(new_stream(source, b"q BT /helv 16 Tf 2 Tr 14 48 Td (KEEP DROP) Tj ET Q"))
        for _ in range(2):
            page = dest.new_page(width=200, height=180)
            page.show_pdf_page(pdf.Rect(5, 5, 175, 75), source)
            resources = int(dest.xref_get_key(page.xref, "Resources")[1].split()[0])
            dest.xref_set_key(resources, "ExtGState", "<< /Thin << /LW .35 /ML 1 >> >>")
            # 两次 Do 使用完全相同的名字。绘制同一条 Tj 时从各自的调用处继承画笔。
            page.set_contents(
                new_stream(
                    dest, (b"q /Thin gs /fzFrm0 Do Q q .83 w 3 M 1 0 0 1 0 -80 cm /fzFrm0 Do Q")
                )
            )
        return dest.tobytes()


@pytest.mark.visual
def test_shared_nested_form_keeps_survivor_and_other_uses() -> None:
    with pdf.open(stream=shared_forms()) as doc:
        page = doc[0]
        prior = page.get_pixmap(dpi=144).samples
        shared = {x: doc.xref_stream(x) for x, *_ in doc[1].get_xobjects()}
        keep = page.search_for("KEEP")[0] + (-2, -2, 2, 2)
        expected = page.get_pixmap(clip=keep, dpi=144).samples
        untouched = pdf.Rect(0, 82, 200, 180)
        expected_second = page.get_pixmap(clip=untouched, dpi=144).samples
        doc.journal_enable()
        doc.journal_start_op("删除共享 Form 中一次出现的目标")
        try:
            page.add_redact_annot(page.search_for("DROP")[0], fill=False)
            assert apply_text_redactions(page)
        finally:
            doc.journal_stop_op()
        assert len(page.search_for("DROP")) == 1
        assert len(page.search_for("KEEP")) == 2
        widths = [s["linewidth"] for s in page.get_texttrace() if s["type"] == 1]
        assert widths == pytest.approx([0.35, 0.83])
        assert page.get_pixmap(clip=keep, dpi=144).samples == expected
        assert page.get_pixmap(clip=untouched, dpi=144).samples == expected_second
        assert doc[1].get_pixmap(dpi=144).samples == prior
        assert all(doc.xref_stream(x) == stream for x, stream in shared.items())
        doc.journal_undo()
        assert doc[0].get_pixmap(dpi=144).samples == prior


@pytest.mark.parametrize("inherited", [False, True])
def test_form_text_clipping_is_rejected(inherited: bool) -> None:
    with pdf.open(stream=shared_forms()) as doc:
        page = doc[0]
        leaf = next(x for x, name, *_ in page.get_xobjects() if name == "fullpage")
        doc.update_stream(
            leaf, doc.xref_stream(leaf).replace(b"2 Tr", b"" if inherited else b"6 Tr")
        )
        if inherited:
            page.set_contents(new_stream(doc, b"q BT 6 Tr ET /fzFrm0 Do Q"))
        page.add_redact_annot((0, 0, 3, 3), fill=False)
        contents = page.get_contents()
        with pytest.raises(UnsupportedStroke, match="裁剪"):
            apply_text_redactions(page)
        assert page.get_contents() == contents
        assert any(page.annots(types=[pdf.PDF_ANNOT_REDACT]))


def test_form_surviving_stroke_without_marker_is_rejected() -> None:
    with pdf.open(stream=shared_forms()) as doc:
        # 模拟过滤器保留文字，却移除了标记。缺少原始画笔时不能把新 Form 作为成功结果。
        with pytest.raises(UnsupportedStroke, match="标记"):
            _rewrite_forms(doc[0], {}, restoring=True)


def test_form_with_missing_resources_does_not_rebind_shared_names() -> None:
    with pdf.open(stream=shared_forms()) as doc:
        page = doc[0]
        leaf = next(x for x, name, *_ in page.get_xobjects() if name == "fullpage")
        doc.xref_set_key(leaf, "Resources", "null")
        contents = page.get_contents()
        page.add_redact_annot((0, 0, 3, 3), fill=False)
        with pytest.raises(UnsupportedStroke, match="独立资源"):
            apply_text_redactions(page)
        assert page.get_contents() == contents


@pytest.mark.visual
def test_resource_free_vector_leaf_is_preserved_alongside_stroked_text_form() -> None:
    with pdf.open(stream=shared_forms()) as doc:
        page = doc[0]
        vector = new_stream(doc, b"q 1 0 0 RG 2 w 10 10 m 50 10 l S Q")
        doc.xref_set_key(vector, "Type", "/XObject")
        doc.xref_set_key(vector, "Subtype", "/Form")
        doc.xref_set_key(vector, "BBox", "[0 0 60 20]")
        resources = int(doc.xref_get_key(page.xref, "Resources")[1].split()[0])
        doc.xref_set_key(resources, "XObject/Border", f"{vector} 0 R")
        page.set_contents(new_stream(doc, page.read_contents() + b" /Border Do"))
        before = page.get_pixmap(dpi=144).samples
        page.add_redact_annot((0, 0, 3, 3), fill=False)
        assert apply_text_redactions(page)
        assert page.get_pixmap(dpi=144).samples == before
