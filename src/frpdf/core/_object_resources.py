"""Keep edited image streams and page XObject bindings independent."""

from __future__ import annotations

import warnings
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from io import BytesIO
from typing import Literal

import pymupdf
from PIL import Image, ImageOps

from frpdf.core._text_stream import protect_page_resources
from frpdf.core.content_stream import Instruction

mu = pymupdf.mupdf


@dataclass(frozen=True, slots=True)
class ImageData:
    """An orientation-normalized raster image ready to embed in a PDF."""

    data: bytes
    width: int
    height: int
    format: Literal["JPEG", "PNG"]
    has_alpha: bool


def read_image(data: bytes) -> ImageData:
    """Decode and validate one raster image, preserving eligible JPEG data and alpha."""
    try:
        with warnings.catch_warnings(), BytesIO(data) as source:
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(source) as original:
                if getattr(original, "n_frames", 1) != 1:
                    raise ValueError("请选择只含一帧的图片")
                original.load()
                if (
                    original.format == "JPEG"
                    and original.mode in {"L", "RGB"}
                    and original.getexif().get(274, 1) == 1
                ):
                    return ImageData(data, original.width, original.height, "JPEG", False)

                oriented = ImageOps.exif_transpose(original)
                has_alpha = "A" in oriented.getbands() or "transparency" in oriented.info
                raster = oriented.convert("RGBA" if has_alpha else "RGB")
                profile = (
                    oriented.info.get("icc_profile") if oriented.mode in {"RGB", "RGBA"} else None
                )
                with BytesIO() as encoded:
                    raster.save(encoded, "PNG", icc_profile=profile)
                    return ImageData(
                        encoded.getvalue(), raster.width, raster.height, "PNG", has_alpha
                    )
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise ValueError("图片尺寸过大，无法嵌入 PDF") from exc
    except (OSError, SyntaxError, OverflowError) as exc:
        raise ValueError("无法读取图片，文件格式不受支持或内容已损坏") from exc


def _native(pdf: pymupdf.Document) -> mu.PdfDocument:
    return mu.pdf_document_from_fz_document(pdf.this)


def _new_image(native: mu.PdfDocument, image: ImageData) -> mu.PdfObj:
    data = mu.fz_new_buffer_from_copied_data(image.data)
    return mu.pdf_add_image(native, mu.fz_new_image_from_buffer(data))


def create_image(pdf: pymupdf.Document, image: ImageData) -> int:
    """Allocate an independently owned Image XObject, preserving encoded JPEG and soft masks."""
    # MuPDF deduplicates add_image within a document. Graft from an empty PDF so
    # unrelated placements with identical decoded pixels never share an editable xref.
    with pymupdf.open() as donor:
        source = _new_image(_native(donor), image)
        graft = _native(pdf).pdf_new_graft_map()
        return mu.pdf_to_num(graft.pdf_graft_mapped_object(source))


def _image_reference(native: mu.PdfDocument, xref: int) -> mu.PdfObj:
    if not 0 < xref < mu.pdf_xref_len(native):
        raise ValueError("图片资源引用无效")
    entry = mu.ll_pdf_get_xref_entry_no_change(native.m_internal, xref)
    generation = 0 if entry.type == "o" else entry.gen
    reference = mu.pdf_new_indirect(native, xref, generation)
    if mu.pdf_to_name(mu.pdf_dict_gets(reference, "Subtype")) != "Image":
        raise ValueError("原资源不再指向图片")
    return reference


def bind_image(page: pymupdf.Page, xref: int) -> str:
    """Give an image a fresh resource name in private copies of this page's dictionaries."""
    reference = _image_reference(_native(page.parent), xref)
    xobjects = mu.pdf_dict_gets(protect_page_resources(page, "XObject"), "XObject")
    name = f"FRPDFImage{xref}"
    while not mu.pdf_is_null(mu.pdf_dict_gets(xobjects, name)):
        name += "_"
    mu.pdf_dict_puts(xobjects, name, reference)
    return name


_RESOURCE_OPERATORS = {
    "Do": "XObject",
    "scn": "Pattern",
    "SCN": "Pattern",
    "gs": "ExtGState",
    "Tf": "Font",
}


def _owning_resources(category: str, item: mu.PdfObj) -> Iterator[mu.PdfObj]:
    """Yield resources local to selected PDF objects that can run further drawing instructions."""
    if category == "XObject":
        if mu.pdf_to_name(mu.pdf_dict_gets(item, "Subtype")) != "Image":
            yield mu.pdf_dict_gets(item, "Resources")
    elif category == "Pattern":
        if mu.pdf_to_int(mu.pdf_dict_gets(item, "PatternType")) == 2:
            yield from _owning_resources("ExtGState", mu.pdf_dict_gets(item, "ExtGState"))
        else:
            yield mu.pdf_dict_gets(item, "Resources")
    elif category == "Font":
        if mu.pdf_to_name(mu.pdf_dict_gets(item, "Subtype")) == "Type3":
            yield mu.pdf_dict_gets(item, "Resources")
    elif category == "ExtGState":
        mask = mu.pdf_dict_gets(item, "SMask")
        if mu.pdf_is_dict(mask):
            yield mu.pdf_dict_gets(mu.pdf_dict_gets(mask, "G"), "Resources")
        font = mu.pdf_array_get(mu.pdf_dict_gets(item, "Font"), 0)
        yield from _owning_resources("Font", font)


def _fully_scoped(resources: mu.PdfObj, depth: int = 0) -> bool:
    # Children without resources may look up names in the page dictionary. Limit
    # traversal of ambiguous deep or cyclic resource graphs and keep the binding.
    if depth >= 16 or not mu.pdf_is_dict(resources):
        return False
    for category in {"XObject", "Pattern", "ExtGState", "Font"}:
        dictionary = mu.pdf_dict_gets(resources, category)
        for index in range(mu.pdf_dict_len(dictionary)):
            item = mu.pdf_dict_get_val(dictionary, index)
            if not all(
                _fully_scoped(child, depth + 1) for child in _owning_resources(category, item)
            ):
                return False
    return True


def _used_names(instructions: Sequence[Instruction]) -> Iterator[tuple[str, str]]:
    for instruction in instructions:
        operator = str(instruction.operator)
        category = _RESOURCE_OPERATORS.get(operator)
        if category and instruction.operands:
            operand = instruction.operands[-1 if category == "Pattern" else 0]
            # Named colors are only present for pattern colors. Ordinary numeric
            # operands here have no resource dependency.
            name = str(operand)
            if name.startswith("/"):
                yield category, name[1:]


def drop_unused_resources(
    page: pymupdf.Page, names: set[str], instructions: Sequence[Instruction]
) -> None:
    """Drop old XObject bindings provably unused by the remaining page contents."""
    if not names:
        return
    page_dict = mu.pdf_load_object(_native(page.parent), page.xref)
    resources = mu.pdf_dict_gets_inheritable(page_dict, "Resources")
    try:
        used = set(_used_names(instructions))
    except UnicodeError:
        return
    candidates = names.difference(name for category, name in used if category == "XObject")
    if not candidates or mu.pdf_array_len(mu.pdf_dict_gets(page_dict, "Annots")):
        return
    for category, name in used:
        item = mu.pdf_dict_gets(mu.pdf_dict_gets(resources, category), name)
        if not all(_fully_scoped(child) for child in _owning_resources(category, item)):
            return
    xobjects = mu.pdf_dict_gets(resources, "XObject")
    present = [
        name for name in sorted(candidates) if not mu.pdf_is_null(mu.pdf_dict_gets(xobjects, name))
    ]
    if present:
        private = mu.pdf_dict_gets(protect_page_resources(page, "XObject"), "XObject")
        for name in present:
            mu.pdf_dict_dels(private, name)
