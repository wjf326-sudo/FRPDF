"""Command-line entry point for running the same tools as the desktop app."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from getpass import getpass
from io import TextIOWrapper
from pathlib import Path
from time import sleep
from typing import TextIO

from frpdf.core.tools.compress import CompressSpec
from frpdf.core.tools.compress import run as run_compress
from frpdf.core.tools.extract import ExtractSpec
from frpdf.core.tools.extract import run as run_extract
from frpdf.core.tools.merge import MergeSpec
from frpdf.core.tools.merge import run as run_merge
from frpdf.core.tools.models import Progress, Spec, ToolError, ToolResult
from frpdf.core.tools.rotate import RotateSpec
from frpdf.core.tools.rotate import run as run_rotate
from frpdf.core.tools.split import SplitSpec
from frpdf.core.tools.split import run as run_split
from frpdf.core.tools.to_excel import ExcelSpec
from frpdf.core.tools.to_excel import run as run_to_excel
from frpdf.core.tools.to_images import ImageFormat, ImageLayout, ImagesSpec
from frpdf.core.tools.to_images import run as run_to_images
from frpdf.core.tools.to_word import WordSpec
from frpdf.core.tools.to_word import run as run_to_word
from frpdf.core.tools.worker import ToolTask

_TOOL_LABELS = {
    "merge": "合并 PDF",
    "split": "拆分 PDF",
    "extract": "提取页面",
    "rotate": "批量旋转",
    "compress": "压缩 PDF",
    "to-images": "PDF 转图片",
    "to-word": "PDF 转 Word",
    "to-excel": "PDF 转 Excel",
}


@dataclass(frozen=True, slots=True)
class ToolCommand:
    """Connect a CLI parser to a tool spec and its importable worker function."""

    configure: Callable[[argparse.ArgumentParser], None]
    make_spec: Callable[[argparse.Namespace], Spec]
    run: Callable[[Spec, Progress], ToolResult]


def _configure_passwords(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--ask-password",
        action="append",
        default=[],
        type=int,
        metavar="序号",
        help="不回显地输入指定源 PDF 的密码",
    )
    parser.add_argument(
        "--password-file",
        action="append",
        default=[],
        metavar="序号=路径",
        help="从指定 UTF-8 文件读取指定源 PDF 的密码",
    )


def _configure_merge(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("inputs", nargs="+", type=Path, metavar="PDF", help="按合并顺序提供源 PDF")
    parser.add_argument("-o", "--output", required=True, type=Path, help="输出 PDF 路径")
    parser.add_argument(
        "--pages",
        action="append",
        default=[],
        metavar="序号=页码范围",
        help="可重复指定，例如 --pages 2=1-3,5,8-",
    )
    _configure_passwords(parser)
    parser.add_argument("--file-bookmarks", action="store_true", help="按文件名添加一级书签")
    parser.add_argument("--overwrite", action="store_true", help="允许替换现有输出文件")


def _configure_split(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("inputs", nargs="+", type=Path, metavar="PDF", help="需要拆分的源 PDF")
    parser.add_argument("-o", "--output", required=True, type=Path, help="要创建的输出文件夹")
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--every", type=int, metavar="页数", help="每隔指定页数拆分")
    modes.add_argument("--ranges", metavar="页码范围", help="为每段范围分别生成文件，例如 1-3,5,8-")
    modes.add_argument("--bookmarks", action="store_true", help="按一级书签分成各段")
    modes.add_argument("--each-page", action="store_true", help="将每页保存成一个文件")
    _configure_passwords(parser)


def _configure_extract(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("inputs", nargs="+", type=Path, metavar="PDF", help="需要提取的源 PDF")
    parser.add_argument(
        "-o", "--output", required=True, type=Path, help="输出 PDF 或逐页模式的新文件夹"
    )
    parser.add_argument(
        "--pages",
        action="append",
        default=[],
        metavar="[序号=]页码范围",
        help="每份源 PDF 的选页，例如 --pages 2=1-3,5,8-。单份输入可省略序号。",
    )
    parser.add_argument("--each-page", action="store_true", help="将每个选中页保存成一个文件")
    parser.add_argument("--overwrite", action="store_true", help="允许替换现有的单个输出 PDF")
    _configure_passwords(parser)


def _indexed_options(values: list[str], count: int, option: str) -> dict[int, str]:
    pairs: dict[int, str] = {}
    for value in values:
        number, separator, argument = value.partition("=")
        if not separator or not number.isascii() or not number.isdecimal() or not argument:
            raise ToolError(f"{option} 必须使用“输入序号=值”格式")
        index = int(number)
        if not 1 <= index <= count or index in pairs:
            raise ToolError(f"{option} 的输入序号超出范围或重复：{index}")
        pairs[index] = argument
    return pairs


def _input_passwords(args: argparse.Namespace) -> tuple[str | None, ...]:
    count = len(args.inputs)
    password_files = _indexed_options(args.password_file, count, "--password-file")
    prompts = args.ask_password
    if (
        any(not 1 <= index <= count for index in prompts)
        or len(set(prompts)) != len(prompts)
        or set(prompts).intersection(password_files)
    ):
        raise ToolError("密码输入序号超出范围或重复")
    if prompts and (sys.stdin is None or not sys.stdin.isatty()):
        raise ToolError("当前无法交互输入密码，请用 --password-file 指定密码文件")
    passwords = {
        index: Path(path).read_text(encoding="utf-8-sig").removesuffix("\n")
        for index, path in password_files.items()
    }
    for index in prompts:
        try:
            passwords[index] = getpass(f"请输入 {args.inputs[index - 1].name} 的密码：")
        except EOFError as error:
            raise ToolError("无法读取 PDF 密码") from error
    return tuple(passwords.get(index) for index in range(1, count + 1))


def _make_merge_spec(args: argparse.Namespace) -> MergeSpec:
    count = len(args.inputs)
    ranges = _indexed_options(args.pages, count, "--pages")
    return MergeSpec(
        inputs=tuple(args.inputs),
        output=args.output,
        page_ranges=tuple(ranges.get(index) for index in range(1, count + 1)),
        passwords=_input_passwords(args),
        file_bookmarks=args.file_bookmarks,
        overwrite=args.overwrite,
    )


def _make_split_spec(args: argparse.Namespace) -> SplitSpec:
    return SplitSpec(
        inputs=tuple(args.inputs),
        output=args.output,
        pages_per_file=args.every,
        ranges=args.ranges,
        by_bookmarks=args.bookmarks,
        each_page=args.each_page,
        passwords=_input_passwords(args),
    )


def _make_extract_spec(args: argparse.Namespace) -> ExtractSpec:
    if args.each_page and args.overwrite:
        raise ToolError("逐页提取需要新文件夹，不能使用 --overwrite")
    return ExtractSpec(
        inputs=tuple(args.inputs),
        output=args.output,
        page_ranges=_indexed_page_ranges(args),
        passwords=_input_passwords(args),
        each_page=args.each_page,
        overwrite=args.overwrite,
    )


def _indexed_page_ranges(args: argparse.Namespace) -> tuple[str | None, ...]:
    count = len(args.inputs)
    values = [f"1={value}" if count == 1 and "=" not in value else value for value in args.pages]
    ranges = _indexed_options(values, count, "--pages")
    return tuple(ranges.get(index) for index in range(1, count + 1))


def _configure_rotate(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("inputs", nargs="+", type=Path, metavar="PDF", help="要旋转的源 PDF")
    parser.add_argument("-o", "--output", required=True, type=Path, help="输出文件或批量新目录")
    parser.add_argument(
        "--angle", required=True, type=int, choices=(90, 180, 270), help="顺时针角度"
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--odd", dest="selection", action="store_const", const="odd", help="奇数页")
    group.add_argument(
        "--even", dest="selection", action="store_const", const="even", help="偶数页"
    )
    group.add_argument("--pages", metavar="范围", help="页码范围，例如 1-3,5")
    parser.set_defaults(selection="all")
    _configure_passwords(parser)
    parser.add_argument("--overwrite", action="store_true", help="允许替换现有的单文件输出")


def _make_rotate_spec(args: argparse.Namespace) -> RotateSpec:
    return RotateSpec(
        inputs=tuple(args.inputs),
        output=args.output,
        overwrite=args.overwrite,
        angle=args.angle,
        selection=args.selection,
        page_range=args.pages,
        passwords=_input_passwords(args),
    )


def _configure_compress(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("inputs", nargs="+", type=Path, metavar="PDF", help="要压缩的源 PDF")
    parser.add_argument("-o", "--output", required=True, type=Path, help="输出文件或批量新目录")
    parser.add_argument(
        "--preset", choices=("lossless", "recommended", "strong", "custom"), default="recommended"
    )
    parser.add_argument("--dpi-threshold", type=int, help="自定义压缩的采样阈值")
    parser.add_argument("--dpi-target", type=int, help="自定义压缩的采样目标")
    parser.add_argument("--quality", type=int, help="自定义 JPEG 质量（1 到 100）")
    parser.add_argument("--scrub-metadata", action="store_true", help="清除文档元数据")
    parser.add_argument("--scrub-thumbnails", action="store_true", help="清除内嵌页缩略图")
    parser.add_argument("--scrub-attachments", action="store_true", help="清除嵌入和附加的文件内容")
    parser.add_argument("--scrub-javascript", action="store_true", help="清除 JavaScript 内容")
    parser.add_argument("--grayscale", action="store_true", help="将页面转为灰度")
    parser.add_argument("--overwrite", action="store_true", help="允许替换现有的单文件输出")
    _configure_passwords(parser)


def _make_compress_spec(args: argparse.Namespace) -> CompressSpec:
    if args.overwrite and len(args.inputs) > 1:
        raise ToolError("批量压缩需要新文件夹，不能使用 --overwrite")
    return CompressSpec(
        inputs=tuple(args.inputs),
        output=args.output,
        overwrite=args.overwrite,
        preset=args.preset,
        dpi_threshold=args.dpi_threshold,
        dpi_target=args.dpi_target,
        quality=args.quality,
        scrub_metadata=args.scrub_metadata,
        scrub_thumbnails=args.scrub_thumbnails,
        scrub_attachments=args.scrub_attachments,
        scrub_javascript=args.scrub_javascript,
        grayscale=args.grayscale,
        passwords=_input_passwords(args),
    )


def _configure_to_images(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("inputs", nargs="+", type=Path, metavar="PDF", help="需要转换的源 PDF")
    parser.add_argument("-o", "--output", required=True, type=Path, help="要创建的输出文件夹")
    parser.add_argument("--dpi", type=int, default=144, help="渲染分辨率（72 到 600）")
    parser.add_argument("--format", choices=("png", "jpg", "jpeg", "tiff"), help="渲染格式")
    parser.add_argument(
        "--pages",
        action="append",
        default=[],
        metavar="[序号=]页码范围",
        help="每份源 PDF 的选页，例如 --pages 2=1-3,5,8-。单份输入可省略序号。",
    )
    layouts = parser.add_mutually_exclusive_group()
    layouts.add_argument(
        "--multipage",
        dest="layout",
        action="store_const",
        const=ImageLayout.MULTIPAGE,
        help="每份源文件生成一个多页 TIFF",
    )
    layouts.add_argument(
        "--long",
        dest="layout",
        action="store_const",
        const=ImageLayout.LONG,
        help="将选中的页面竖向拼成一张长图",
    )
    layouts.add_argument(
        "--embedded",
        dest="layout",
        action="store_const",
        const=ImageLayout.EMBEDDED,
        help="提取 PDF 内嵌图片",
    )
    parser.set_defaults(layout=ImageLayout.PAGES)
    _configure_passwords(parser)


def _make_to_images_spec(args: argparse.Namespace) -> ImagesSpec:
    default_format = ImageFormat.TIFF if args.layout is ImageLayout.MULTIPAGE else ImageFormat.PNG
    return ImagesSpec(
        inputs=tuple(args.inputs),
        output=args.output,
        page_ranges=_indexed_page_ranges(args),
        passwords=_input_passwords(args),
        dpi=args.dpi,
        image_format=args.format or default_format,
        layout=args.layout,
    )


def _configure_conversion(parser: argparse.ArgumentParser, extension: str) -> None:
    parser.add_argument("inputs", nargs="+", type=Path, metavar="PDF", help="需要转换的源 PDF")
    parser.add_argument(
        "-o",
        "--output",
        required=True,
        type=Path,
        help=f"单文件输出 .{extension}，多文件输出到新文件夹",
    )
    parser.add_argument(
        "--pages",
        action="append",
        default=[],
        metavar="[序号=]页码范围",
        help="每份源 PDF 的选页，例如 --pages 2=1-3,5,8-。单份输入可省略序号。",
    )
    parser.add_argument("--overwrite", action="store_true", help="允许替换现有的单个输出文件")
    _configure_passwords(parser)


def _configure_to_word(parser: argparse.ArgumentParser) -> None:
    _configure_conversion(parser, "docx")


def _configure_to_excel(parser: argparse.ArgumentParser) -> None:
    _configure_conversion(parser, "xlsx")
    parser.add_argument("--borderless", action="store_true", help="尝试识别无框线表格")
    parser.add_argument("--single-sheet", action="store_true", help="将表格汇总到同一个工作表")
    parser.add_argument("--text-fallback", action="store_true", help="无表格时按行导出文字")


def _make_to_word_spec(args: argparse.Namespace) -> WordSpec:
    if args.overwrite and len(args.inputs) > 1:
        raise ToolError("批量转换需要新文件夹，不能使用 --overwrite")
    return WordSpec(
        inputs=tuple(args.inputs),
        output=args.output,
        page_ranges=_indexed_page_ranges(args),
        passwords=_input_passwords(args),
        overwrite=args.overwrite,
    )


def _make_to_excel_spec(args: argparse.Namespace) -> ExcelSpec:
    if args.overwrite and len(args.inputs) > 1:
        raise ToolError("批量转换需要新文件夹，不能使用 --overwrite")
    return ExcelSpec(
        inputs=tuple(args.inputs),
        output=args.output,
        page_ranges=_indexed_page_ranges(args),
        passwords=_input_passwords(args),
        overwrite=args.overwrite,
        borderless=args.borderless,
        single_sheet=args.single_sheet,
        text_fallback=args.text_fallback,
    )


TOOL_COMMANDS: dict[str, ToolCommand] = {
    "merge": ToolCommand(_configure_merge, _make_merge_spec, run_merge),
    "split": ToolCommand(_configure_split, _make_split_spec, run_split),
    "extract": ToolCommand(_configure_extract, _make_extract_spec, run_extract),
    "rotate": ToolCommand(_configure_rotate, _make_rotate_spec, run_rotate),
    "compress": ToolCommand(_configure_compress, _make_compress_spec, run_compress),
    "to-images": ToolCommand(_configure_to_images, _make_to_images_spec, run_to_images),
    "to-word": ToolCommand(_configure_to_word, _make_to_word_spec, run_to_word),
    "to-excel": ToolCommand(_configure_to_excel, _make_to_excel_spec, run_to_excel),
}


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="frpdf cli", description="FRPDF PDF 工具箱")
    subparsers = parser.add_subparsers(dest="tool", required=True)
    for name, label in _TOOL_LABELS.items():
        command = TOOL_COMMANDS.get(name)
        description = label if command is not None else f"{label}（待实现）"
        tool_parser = subparsers.add_parser(name, help=description, description=description)
        if command is not None:
            command.configure(tool_parser)
    return parser


def _write_line(stream: TextIO | None, message: str) -> None:
    if stream is not None:
        stream.write(f"{message}\n")
        stream.flush()


def _run_command(command: ToolCommand, spec: Spec) -> int:
    with ToolTask(command.run, spec) as task:
        try:
            while not task.finished:
                for update in task.poll():
                    message = f" {update.message}" if update.message else ""
                    _write_line(sys.stderr, f"[{update.done}/{update.total}]{message}")
                if not task.finished:
                    sleep(0.02)
        except KeyboardInterrupt:
            task.cancel()
            raise
        if task.cancelled:
            _write_line(sys.stderr, "任务已取消")
            return 130
        if task.error is not None:
            raise task.error
        if task.result is None:
            raise ToolError("任务缺少结果")
        for message in task.result.messages:
            _write_line(sys.stderr, message)
        for path in task.result.outputs:
            _write_line(sys.stdout, str(path))
    return 0


def main(argv: list[str] | None = None) -> int:
    """Parse a tool invocation, report progress and return its exit status."""
    if not os.environ.get("PYTHONIOENCODING"):
        for stream in (sys.stdout, sys.stderr):
            if isinstance(stream, TextIOWrapper) and not stream.isatty():
                stream.reconfigure(encoding="utf-8")

    parser = _build_parser()
    arguments = parser.parse_args(argv)
    command = TOOL_COMMANDS.get(arguments.tool)
    if command is None:
        parser.error(f"工具 {arguments.tool} 尚未实现")

    try:
        return _run_command(command, command.make_spec(arguments))
    except KeyboardInterrupt:
        _write_line(sys.stderr, "任务已取消")
        return 130
    except (ToolError, OSError, ValueError) as error:
        _write_line(sys.stderr, f"任务失败：{error}")
        return 1
