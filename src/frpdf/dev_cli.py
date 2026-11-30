"""Headless developer entry point for the production text editing engine."""

from __future__ import annotations

import argparse
import os
import sys
from getpass import getpass
from io import TextIOWrapper
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TextIO

from frpdf.core.document import PdfDocument, PdfOpenError
from frpdf.core.export import EncryptionChoice, PdfSaveError, SaveOptions
from frpdf.core.text_edit import TextEditError, layout_block_text, replace_block, rewrite_block
from frpdf.core.text_model import TextBlock, extract_blocks, page_edit_reason
from frpdf.core.tools.models import Spec, ToolError
from frpdf.core.tools.output import ensure_distinct_output
from frpdf.platform.files import publish_new
from frpdf.visual_report import capture, compare, write_report


def _line(stream: TextIO | None, message: str) -> None:
    if stream is not None:
        stream.write(message + "\n")


def _password(args: argparse.Namespace) -> str | None:
    if args.password_file is not None:
        return args.password_file.read_text(encoding="utf-8-sig").removesuffix("\n")
    if args.ask_password:
        if sys.stdin is None or not sys.stdin.isatty():
            raise TextEditError("当前无法交互输入密码，请指定 --password-file")
        return getpass("请输入 PDF 打开密码：")
    return None


def _selector(blocks: list[TextBlock], value: str) -> TextBlock:
    if value.isascii() and value.isdecimal():
        index = int(value)
        if 1 <= index <= len(blocks):
            return blocks[index - 1]
    else:
        for block in blocks:
            if block.id == value:
                return block
    raise TextEditError("未找到段落，请用 --list-blocks 查看该页的段落编号")


def _report_destination(output: Path) -> Path:
    return output.with_name(output.stem + "-report")


def _edit(document: PdfDocument, page_no: int, args: argparse.Namespace, block: TextBlock) -> Path:
    output = args.output.absolute()
    if output.suffix.casefold() != ".pdf":
        raise TextEditError("输出文件必须使用 .pdf 扩展名")
    ensure_distinct_output(Spec(inputs=(args.input,), output=output))
    if output.exists() and (not args.overwrite or not output.is_file()):
        raise TextEditError("输出位置已存在，请改用新文件名或指定 --overwrite")
    report_path = _report_destination(output)
    if args.report:
        ensure_distinct_output(Spec(inputs=(args.input,), output=report_path))
        if report_path.exists():
            raise TextEditError(f"视觉报告文件夹已存在：{report_path}")

    before = capture(document._pdf[page_no]) if args.report else None
    if args.text == block.text:
        result = rewrite_block(document, page_no, block)
    else:
        runs = layout_block_text(document, page_no, block, args.text)
        result = replace_block(document, page_no, block, runs)
    options = SaveOptions(encryption=EncryptionChoice.KEEP if document.is_encrypted else None)

    with TemporaryDirectory(prefix=".frpdf-edit-", dir=output.parent) as folder:
        pending = Path(folder)
        draft = pending / "candidate.pdf"
        document.save_as(draft, options)
        if before is not None:
            with PdfDocument.open(draft, document._opening_password) as reopened:
                page = reopened._pdf[page_no]
                rendered = compare(before, capture(page), page.rect, result.bbox)
                if not rendered.passed:
                    raise TextEditError("保存重开后，编辑区域外的像素差异超出阈值")
                write_report(pending / "report", [(f"第 {page_no + 1} 页文字编辑", rendered)])
        ensure_distinct_output(Spec(inputs=(args.input,), output=output))
        if args.overwrite:
            draft.replace(output)
        else:
            publish_new(draft, output)
        if before is not None:
            try:
                publish_new(pending / "report", report_path)
            except OSError as error:
                raise TextEditError(f"PDF 已保存到 {output}，无法发布视觉报告：{error}") from error
            _line(sys.stderr, f"视觉报告 {report_path / 'index.html'}")
    return output


def _run(args: argparse.Namespace) -> int:
    with PdfDocument.open(args.input, _password(args)) as document:
        page_no = args.page - 1
        if not 0 <= page_no < document.page_count:
            raise TextEditError(f"页码必须在 1 到 {document.page_count} 之间")
        blocks = extract_blocks(document, page_no)
        if args.list_blocks:
            if not blocks:
                _line(sys.stdout, page_edit_reason(document, page_no) or "本页没有文字段落")
            for index, block in enumerate(blocks, 1):
                status = "可编辑" if block.editable else f"只读（{block.reason}）"
                summary = block.text.replace("\r", " ").replace("\n", " ↵ ")
                _line(sys.stdout, f"{index} [{block.id}] {status} {summary}")
            return 0
        if not blocks:
            raise TextEditError(page_edit_reason(document, page_no) or "本页没有文字段落")
        output = _edit(document, page_no, args, _selector(blocks, args.block))
        _line(sys.stdout, str(output))
    return 0


def main(argv: list[str] | None = None) -> int:
    """Run a local headless edit or list page-local block identifiers."""
    if not os.environ.get("PYTHONIOENCODING"):
        for stream in (sys.stdout, sys.stderr):
            if isinstance(stream, TextIOWrapper) and not stream.isatty():
                stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="frpdf dev", description="FRPDF 文字编辑开发者命令")
    commands = parser.add_subparsers(dest="command", required=True)
    edit = commands.add_parser("edit-text", help="在指定 PDF 页编辑文字段落")
    edit.add_argument("input", type=Path, metavar="PDF")
    edit.add_argument("--page", required=True, type=int, help="从 1 开始的页码")
    edit.add_argument("--block", help="列表中的序号或括号内的段落编号")
    edit.add_argument("--text", help="用输入的文字替换该段落，空字符串表示删除")
    edit.add_argument("-o", "--output", type=Path, help="输出 PDF 路径")
    edit.add_argument("--list-blocks", action="store_true", help="列出该页的段落与只读原因")
    edit.add_argument("--overwrite", action="store_true", help="允许替换已有输出文件")
    edit.add_argument("--report", action="store_true", help="同时生成保存重开的视觉比较报告")
    password = edit.add_mutually_exclusive_group()
    password.add_argument("--ask-password", action="store_true", help="读取不回显的打开密码")
    password.add_argument("--password-file", type=Path, help="从 UTF-8 文件读打开密码")
    args = parser.parse_args(argv)
    if args.list_blocks:
        if (
            args.block is not None
            or args.text is not None
            or args.output is not None
            or args.report
            or args.overwrite
        ):
            edit.error("--list-blocks 仅接受输入 PDF、页码和打开密码")
    elif args.block is None or args.text is None or args.output is None:
        edit.error("编辑文字需要 --block、--text 和 --output")
    try:
        return _run(args)
    except KeyboardInterrupt:
        _line(sys.stderr, "任务已取消")
        return 130
    except (OSError, ValueError, ToolError, PdfOpenError, PdfSaveError) as error:
        _line(sys.stderr, f"文字编辑失败：{error}")
        return 1
