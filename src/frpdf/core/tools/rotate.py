"""Rotate selected pages while retaining each document's catalog and protection."""

from __future__ import annotations

from dataclasses import dataclass, field

from frpdf.core import pages
from frpdf.core.export import EncryptionChoice, SaveOptions, save_document
from frpdf.core.page_ranges import parse_page_ranges
from frpdf.core.tools.models import Progress, Spec, ToolError, ToolResult, check_cancelled
from frpdf.core.tools.pdf import open_tool_pdf, unique_pdf_stem


@dataclass(frozen=True, slots=True, kw_only=True)
class RotateSpec(Spec):
    """Rotate all, odd, even, or explicitly selected pages in each input."""

    angle: int
    selection: str = "all"
    page_range: str | None = None
    passwords: tuple[str | None, ...] = field(default=(), repr=False)


def _pages_for(spec: RotateSpec, count: int) -> range | tuple[int, ...]:
    if spec.page_range is not None:
        return parse_page_ranges(spec.page_range, count)
    return {"all": range(count), "odd": range(0, count, 2), "even": range(1, count, 2)}[
        spec.selection
    ]


def run(spec: RotateSpec, progress: Progress) -> ToolResult:
    """Write a rotated copy of each input to staged output."""
    count = len(spec.inputs)
    if not count:
        raise ToolError("请选择要旋转的 PDF")
    if spec.angle not in (90, 180, 270):
        raise ToolError("旋转角度必须为 90、180 或 270 度")
    if spec.selection not in ("all", "odd", "even") or (
        spec.selection != "all" and spec.page_range is not None
    ):
        raise ToolError("请选择一种旋转范围")
    passwords = spec.passwords or (None,) * count
    if len(passwords) != count:
        raise ToolError("密码必须与输入文件一一对应")

    check_cancelled(progress)
    if count > 1:
        spec.output.mkdir()
    stems: set[str] = set()
    outputs = []
    for index, (source, password) in enumerate(zip(spec.inputs, passwords, strict=True)):
        check_cancelled(progress)
        progress.update(index, count, f"正在旋转 {source.name}")
        output = (
            spec.output
            if count == 1
            else spec.output / f"{unique_pdf_stem(source, stems)}_rotated.pdf"
        )
        try:
            with open_tool_pdf(source, password) as document:
                if document.is_read_only:
                    raise ToolError(f"{source.name}：原 PDF 的权限禁止旋转页面")
                pages.rotate(document, _pages_for(spec, document.page_count), spec.angle)
                check_cancelled(progress)
                encryption = EncryptionChoice.KEEP if document.is_encrypted else None
                save_document(document, output, SaveOptions(encryption=encryption))
        except ToolError:
            raise
        except (RuntimeError, ValueError, OSError) as error:
            raise ToolError(f"{source.name}：{error}") from error
        outputs.append(output)
    check_cancelled(progress)
    progress.update(count, count, "旋转完成")
    return ToolResult(tuple(outputs))
