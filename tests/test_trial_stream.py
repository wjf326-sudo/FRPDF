"""原字体引用绑定到本页时，不改变其他页可见的资源。"""

import pymupdf as pdf
from spikes.trial_stream import bind_source_fonts


def test_binding_font_uses_private_page_resources_and_preserves_occupied_names() -> None:
    with pdf.open() as fixture:
        first = fixture.new_page()
        original = first.insert_font(fontname="helv")
        first_ref = first.xref
        resources = fixture.xref_get_key(first_ref, "Resources")[1]
        peer = fixture.new_page()
        fixture.xref_set_key(peer.xref, "Resources", resources)
        extra = fixture.new_page().insert_font(fontname="cour")
        reserved = f"FRPDFSource{extra}"
        fixture.xref_set_key(int(resources.split()[0]), f"Font/{reserved}", f"{original} 0 R")
        data = fixture.tobytes()
    with pdf.open(stream=data) as doc:
        page = doc[0]
        shared = doc.xref_object(int(resources.split()[0]))
        doc.journal_enable()
        doc.journal_start_op("引用原字体")
        aliases = bind_source_fonts(page, {original, extra})
        doc.journal_stop_op()
        assert aliases[original] in {"helv", reserved}
        assert aliases[extra] not in {"helv", reserved}
        assert doc.xref_get_key(page.xref, f"Resources/Font/{aliases[extra]}")[1] == f"{extra} 0 R"
        assert doc.xref_get_key(page.xref, f"Resources/Font/{reserved}")[1] == f"{original} 0 R"
        assert doc.xref_get_key(doc[1].xref, "Resources")[1] == resources
        assert doc.xref_object(int(resources.split()[0])) == shared
        doc.journal_undo()
        assert doc.xref_get_key(doc[0].xref, "Resources")[1] == resources
