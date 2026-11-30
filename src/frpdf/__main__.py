"""Entry point for source, installed and frozen builds."""

from __future__ import annotations

import argparse
import multiprocessing
import sys
from pathlib import Path

from frpdf.release_info import release_info


def main(argv: list[str] | None = None) -> int:
    """Start the desktop application or respond to an entry-point option."""
    arguments = sys.argv[1:] if argv is None else argv
    if arguments and arguments[0] == "cli":
        from frpdf.cli import main as cli_main

        return cli_main(arguments[1:])
    if arguments and arguments[0] == "dev":
        from frpdf.dev_cli import main as dev_main

        return dev_main(arguments[1:])

    parser = argparse.ArgumentParser(prog="frpdf", description="FRPDF PDF 编辑器")
    parser.add_argument("pdf", nargs="?", type=Path, help="要打开的 PDF 文件")
    parser.add_argument("--version", action="version", version=f"FRPDF {release_info().version}")
    args = parser.parse_args(arguments)

    from frpdf.app import run

    return run(args.pdf)


if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
