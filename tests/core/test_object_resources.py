"""Exercise image stream ownership, encoded data, and dependency-aware cleanup."""

from io import BytesIO

import pymupdf
import pytest
from PIL import Image

from frpdf.core._object_resources import bind_image, create_image, drop_unused_resources, read_image
from frpdf.core._text_stream import new_stream
from frpdf.core.content_stream import parse_content_stream


def test_create_image_preserves_jpeg_bytes_and_allocates_independent_xrefs() -> None:
    encoded = BytesIO()
    Image.new("RGB", (9, 13), (44, 70, 190)).save(encoded, "JPEG")
    data = encoded.getvalue()
    image = read_image(data)
    assert (image.format, image.width, image.height, image.has_alpha) == ("JPEG", 9, 13, False)
    with pymupdf.open() as pdf:
        first = create_image(pdf, image)
        second = create_image(pdf, image)
        assert first != second
        for xref in (first, second):
            embedded = pdf.extract_image(xref)
            assert embedded["ext"] == "jpeg" and embedded["image"] == data


def test_read_image_validates_bytes_and_normalizes_exif_orientation() -> None:
    with pytest.raises(ValueError, match="无法读取图片"):
        read_image(b"not an image")
    encoded = BytesIO()
    exif = Image.Exif()
    exif[274] = 6
    Image.new("RGB", (9, 13)).save(encoded, "JPEG", exif=exif)
    image = read_image(encoded.getvalue())
    assert (image.format, image.width, image.height) == ("PNG", 13, 9)
    with Image.open(BytesIO(image.data)) as normalized:
        assert normalized.size == (13, 9)
        assert normalized.getexif().get(274) is None


def test_binding_alpha_image_separates_shared_inherited_resources_through_history() -> None:
    encoded = BytesIO()
    Image.new("RGBA", (6, 6), (240, 10, 20, 100)).save(encoded, "PNG")
    image = read_image(encoded.getvalue())
    assert image.has_alpha
    with pymupdf.open() as pdf:
        pdf.new_page(width=100, height=100)
        pdf.new_page(width=100, height=100)
        page, peer = pdf[0], pdf[1]
        resources = pdf.get_new_xref()
        pdf.update_object(resources, "<< /XObject << >> >>")
        parent = int(pdf.xref_get_key(page.xref, "Parent")[1].split()[0])
        pdf.xref_set_key(parent, "Resources", f"{resources} 0 R")
        for item in (page, peer):
            pdf.xref_set_key(item.xref, "Resources", "null")
        original_resources = pdf.xref_object(resources)
        original_peer = peer.get_pixmap().samples

        pdf.journal_enable()
        pdf.journal_start_op("add alpha image")
        xref = create_image(pdf, image)
        first = bind_image(page, xref)
        second = bind_image(page, xref)
        assert first != second
        stream = f"q 42 0 0 42 29 29 cm /{first} Do Q".encode("ascii")
        page.set_contents(new_stream(pdf, stream))
        drop_unused_resources(page, {first, second}, parse_content_stream(stream).instructions)
        pdf.journal_stop_op()

        [(reference, mask, *_, name, _)] = pdf[0].get_images(full=False)
        assert reference == xref and mask > 0 and name == first
        actual = pdf[0].get_pixmap().pixel(50, 50)
        assert actual == pytest.approx((249, 159, 163), abs=2)
        assert pdf[1].get_pixmap().samples == original_peer and not pdf[1].get_images()
        assert pdf.xref_object(resources) == original_resources
        pdf.journal_undo()
        assert not pdf[0].get_images() and pdf[0].get_pixmap().pixel(50, 50) == (255, 255, 255)
        pdf.journal_redo()
        assert pdf[0].get_pixmap().pixel(50, 50) == actual


@pytest.mark.parametrize("consumer", ["form", "pattern", "soft-mask", "shading", "type3"])
@pytest.mark.parametrize("local", [False, True])
def test_drop_checks_indirect_scopes_before_pruning_page_image(consumer: str, local: bool) -> None:
    encoded = BytesIO()
    Image.new("RGB", (3, 3), (10, 120, 35)).save(encoded, "PNG")
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        image = create_image(pdf, read_image(encoded.getvalue()))
        child = pdf.get_new_xref()
        local_resources = f"/Resources << /XObject << /Image {image} 0 R >> >>" if local else ""
        form = f"<< /Type /XObject /Subtype /Form /BBox [0 0 1 1] {local_resources} >>"
        additional = ""
        xobjects = f"/Image {image} 0 R"
        if consumer == "form":
            pdf.update_object(child, form)
            xobjects += f" /Child {child} 0 R"
            stream = b"/Child Do"
        elif consumer == "pattern":
            pdf.update_object(child, f"<< /PatternType 1 {local_resources} >>")
            additional = f"/Pattern << /Child {child} 0 R >>"
            stream = b"/Pattern cs /Child scn 0 0 15 15 re f"
        elif consumer == "soft-mask":
            pdf.update_object(child, form)
            additional = f"/ExtGState << /Child << /SMask << /G {child} 0 R >> >> >>"
            stream = b"/Child gs 0 0 15 15 re f"
        elif consumer == "shading":
            pdf.update_object(child, form)
            additional = (
                "/Pattern << /Child << /PatternType 2 "
                f"/ExtGState << /SMask << /G {child} 0 R >> >> >> >>"
            )
            stream = b"/Pattern cs /Child scn 0 0 15 15 re f"
        else:
            pdf.update_object(child, f"<< /Subtype /Type3 {local_resources} >>")
            additional = f"/Font << /Child {child} 0 R >>"
            stream = b"BT /Child 12 Tf (A) Tj ET"
        pdf.update_stream(child, b"/Image Do")
        pdf.xref_set_key(page.xref, "Resources", f"<< /XObject << {xobjects} >> {additional} >>")
        drop_unused_resources(page, {"Image"}, parse_content_stream(stream).instructions)
        assert pdf.xref_get_key(page.xref, "Resources/XObject/Image")[0] == (
            "null" if local else "xref"
        )
