"""Render selected PDF pages or extract their embedded image data."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from enum import StrEnum
from io import BytesIO
from pathlib import Path

import pikepdf
import pymupdf
from PIL import Image, TiffImagePlugin

from frpdf.core.document import PdfReadOnlyError
from frpdf.core.geometry import display_scale
from frpdf.core.page_ranges import parse_page_ranges
from frpdf.core.pages import _copy_allowed
from frpdf.core.tools.models import Progress, Spec, ToolError, ToolResult, check_cancelled
from frpdf.core.tools.pdf import open_tool_pdf, unique_pdf_stem

# Libjpeg's encodable dimension is smaller than the 16-bit JPEG field permits.
_MAX_JPEG_EDGE = 65_500


class ImageFormat(StrEnum):
    """Raster formats supported for rendered pages."""

    PNG = "png"
    JPG = "jpg"
    TIFF = "tiff"


class ImageLayout(StrEnum):
    """Options for grouping or extracting images."""

    PAGES = "pages"
    MULTIPAGE = "multipage"
    LONG = "long"
    EMBEDDED = "embedded"


@dataclass(frozen=True, slots=True, kw_only=True)
class ImagesSpec(Spec):
    """Choose page ranges, raster format and image layout per batch."""

    page_ranges: tuple[str | None, ...] = ()
    passwords: tuple[str | None, ...] = field(default=(), repr=False)
    dpi: int = 144
    image_format: ImageFormat | str = ImageFormat.PNG
    layout: ImageLayout | str = ImageLayout.PAGES


@dataclass(frozen=True, slots=True)
class _InlineSource:
    item: pikepdf.ContentStreamInlineImage
    color_space: str | None


def _rastersize(page: pymupdf.Page, dpi: int) -> tuple[int, int]:
    scale = display_scale(1, dpi)
    bounds = (page.rect * pymupdf.Matrix(scale, scale)).irect
    return bounds.width, bounds.height


def _check_jpeg_size(size: tuple[int, int]) -> None:
    if max(size) > _MAX_JPEG_EDGE:
        raise ToolError("JPG 的宽和高最多为 65500 像素，请降低 DPI 或改用 PNG / TIFF")


def _render(page: pymupdf.Page, dpi: int) -> Image.Image:
    pixmap = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
    return Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)


def _save(image: Image.Image, output: Path, image_format: ImageFormat, dpi: int) -> None:
    if image_format is ImageFormat.JPG:
        image.save(output, format="JPEG", dpi=(dpi, dpi), quality=90, subsampling=0)
    elif image_format is ImageFormat.TIFF:
        image.save(output, format="TIFF", dpi=(dpi, dpi), compression="tiff_deflate")
    else:
        image.save(output, format="PNG", dpi=(dpi, dpi))


def _render_selection(
    pdf: pymupdf.Document,
    pages: range | tuple[int, ...],
    prefix: Path,
    spec: ImagesSpec,
    image_format: ImageFormat,
    layout: ImageLayout,
    report: Callable[[int, int], None],
) -> list[Path]:
    dpi = spec.dpi
    suffix = f".{image_format}"
    if layout is ImageLayout.LONG:
        sizes = [_rastersize(pdf[index], dpi) for index in pages]
        size = (max(width for width, _ in sizes), sum(height for _, height in sizes))
        if image_format is ImageFormat.JPG:
            _check_jpeg_size(size)
        output = prefix.with_name(f"{prefix.name}_long{suffix}")
        with Image.new("RGB", size, "white") as canvas:
            top = 0
            for part, index in enumerate(pages):
                report(part, index)
                with _render(pdf[index], dpi) as image:
                    canvas.paste(image, ((canvas.width - image.width) // 2, top))
                    top += image.height
            _save(canvas, output, image_format, dpi)
        return [output]
    if layout is ImageLayout.MULTIPAGE:
        output = prefix.with_name(f"{prefix.name}{suffix}")
        with output.open("w+b") as stream, TiffImagePlugin.AppendingTiffWriter(stream) as writer:
            for part, index in enumerate(pages):
                report(part, index)
                with _render(pdf[index], dpi) as image:
                    image.save(writer, format="TIFF", dpi=(dpi, dpi), compression="tiff_deflate")
                writer.newFrame()
        return [output]

    outputs: list[Path] = []
    for part, index in enumerate(pages):
        report(part, index)
        page = pdf[index]
        if image_format is ImageFormat.JPG:
            _check_jpeg_size(_rastersize(page, dpi))
        output = prefix.with_name(f"{prefix.name}_{index + 1}{suffix}")
        with _render(page, dpi) as image:
            _save(image, output, image_format, dpi)
        outputs.append(output)
    return outputs


def _write_embedded(prefix: Path, ext: str, payload: bytes) -> Path:
    if not (ext.isascii() and ext.isalnum() and payload):
        raise ToolError("无法安全写入此图片的原始数据")
    ext = "jpg" if ext == "jpeg" else ext
    output = prefix.with_name(f"{prefix.name}.{ext}")
    output.write_bytes(payload)
    return output


def _image_occurrences(
    pdf: pymupdf.Document,
    scratch: pikepdf.Pdf,
    contents: bytes,
    resources: pymupdf.mupdf.PdfObj,
    forms: frozenset[int] = frozenset(),
) -> Iterator[int | _InlineSource]:
    # Resolve Do operators against their resource scope. MuPDF's inferred image-info
    # references use decoded-pixel digests and conflate byte-distinct originals.
    objects = resources.pdf_dict_gets("XObject")
    for item in pikepdf.parse_content_stream(scratch.make_stream(contents)):
        if isinstance(item, pikepdf.ContentStreamInlineImage):
            color_space = None
            name = item.iimage.obj.get("/ColorSpace")
            if isinstance(name, pikepdf.Name):
                names = resources.pdf_dict_gets("ColorSpace")
                resolved = names.pdf_dict_gets(str(name).removeprefix("/")).pdf_to_name()
                if resolved in ("DeviceGray", "DeviceRGB", "DeviceCMYK"):
                    color_space = resolved
            yield _InlineSource(item, color_space)
        elif str(item.operator) == "Do" and item.operands:
            name = str(item.operands[0]).removeprefix("/")
            resource = objects.pdf_dict_gets(name)
            subtype = resource.pdf_dict_gets("Subtype").pdf_to_name()
            xref = resource.pdf_to_num()
            if subtype == "Image" and xref > 0:
                yield xref
            elif subtype == "Form" and xref > 0 and xref not in forms:
                local = resource.pdf_dict_gets("Resources")
                yield from _image_occurrences(
                    pdf,
                    scratch,
                    pdf.xref_stream(xref),
                    resources if local.pdf_is_null() else local,
                    forms | {xref},
                )


def _inline_image_data(source: _InlineSource) -> tuple[str, bytes]:
    # The temporary page need not be as large as the image. Using a valid fixed page
    # size also keeps images smaller than three pixels on an edge extractable.
    with pikepdf.Pdf.new() as scratch, BytesIO() as payload:
        page = scratch.add_blank_page(page_size=(3, 3))
        page.Contents = scratch.make_stream(pikepdf.unparse_content_stream([source.item]))
        page.externalize_inline_images(min_size=0)
        stream = next(iter(page.Resources.XObject.values()))
        if source.color_space is not None:
            stream.ColorSpace = pikepdf.Name(f"/{source.color_space}")
        image = pikepdf.PdfImage(stream)
        extension = image.extract_to(stream=payload).removeprefix(".")
        return extension, payload.getvalue()


def _extract_embedded(
    pdf: pymupdf.Document,
    pages: range | tuple[int, ...],
    prefix: Path,
    report: Callable[[int, int], None],
    progress: Progress,
) -> list[Path]:
    outputs: list[Path] = []
    seen: set[int] = set()
    native = pymupdf.mupdf.pdf_document_from_fz_document(pdf.this)
    for part, index in enumerate(pages):
        report(part, index)
        page = pdf[index]
        resources = native.pdf_load_object(page.xref).pdf_dict_gets_inheritable("Resources")
        with pikepdf.Pdf.new() as scratch:
            occurrences = _image_occurrences(pdf, scratch, page.read_contents(), resources)
            for number, occurrence in enumerate(occurrences, 1):
                check_cancelled(progress)
                name = prefix.with_name(f"{prefix.name}_p{index + 1}_img{number}")
                if isinstance(occurrence, _InlineSource):
                    ext, payload = _inline_image_data(occurrence)
                    outputs.append(_write_embedded(name, ext, payload))
                    continue
                if occurrence in seen:
                    continue
                image = pdf.extract_image(occurrence)
                if not image:
                    raise ToolError(f"无法读取第 {index + 1} 页的第 {number} 张图片")
                outputs.append(_write_embedded(name, image["ext"], image["image"]))
                seen.add(occurrence)
                mask_xref = image.get("smask", 0)
                if mask_xref:
                    mask = pdf.extract_image(mask_xref)
                    if not mask:
                        raise ToolError(f"无法读取第 {index + 1} 页的图片遮罩")
                    mask_name = name.with_name(f"{name.name}_mask")
                    outputs.append(_write_embedded(mask_name, mask["ext"], mask["image"]))
    return outputs


def run(spec: ImagesSpec, progress: Progress) -> ToolResult:
    """Convert PDFs to a new directory while preserving the original files."""
    count = len(spec.inputs)
    if not count:
        raise ToolError("请选择源 PDF")
    if type(spec.dpi) is not int or not 72 <= spec.dpi <= 600:
        raise ToolError("DPI 必须为 72 到 600 之间的整数")
    image_format = ImageFormat("jpg" if spec.image_format == "jpeg" else spec.image_format)
    layout = ImageLayout(spec.layout)
    if layout is ImageLayout.MULTIPAGE and image_format is not ImageFormat.TIFF:
        raise ToolError("多页输出需要 TIFF 格式")
    ranges = spec.page_ranges or (None,) * count
    passwords = spec.passwords or (None,) * count
    if len(ranges) != count or len(passwords) != count:
        raise ToolError("页码范围和密码必须与输入文件一一对应")

    check_cancelled(progress)
    spec.output.mkdir()
    outputs: list[Path] = []
    messages: list[str] = []
    stems: set[str] = set()
    for index, (path, selection, password) in enumerate(
        zip(spec.inputs, ranges, passwords, strict=True)
    ):
        check_cancelled(progress)
        prefix = spec.output / unique_pdf_stem(path, stems)
        try:
            with open_tool_pdf(path, password) as document:
                _copy_allowed(document)
                pages = (
                    range(document.page_count)
                    if selection is None
                    else parse_page_ranges(selection, document.page_count)
                )

                def report(
                    part: int,
                    page: int,
                    *,
                    file_index: int = index,
                    file_name: str = path.name,
                    page_count: int = len(pages),
                ) -> None:
                    check_cancelled(progress)
                    progress.update(
                        100 * file_index + 100 * part // page_count,
                        100 * count,
                        f"正在处理 {file_name} 第 {page + 1} 页",
                    )

                if layout is ImageLayout.EMBEDDED:
                    selected = _extract_embedded(document._pdf, pages, prefix, report, progress)
                    if not selected:
                        messages.append(f"{path.name}：所选页面没有可提取的图片")
                else:
                    selected = _render_selection(
                        document._pdf, pages, prefix, spec, image_format, layout, report
                    )
                outputs.extend(selected)
        except (
            PdfReadOnlyError,
            OSError,
            ValueError,
            pikepdf.PdfError,
            pikepdf.UnsupportedImageTypeError,
        ) as error:
            raise ToolError(f"{path.name}：{error}") from error
    if not outputs:
        spec.output.rmdir()
    check_cancelled(progress)
    progress.update(100 * count, 100 * count, "图片转换完成")
    return ToolResult(tuple(outputs), tuple(messages))
