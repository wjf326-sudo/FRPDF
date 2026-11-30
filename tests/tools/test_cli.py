"""Exercise the CLI entry point with a real worker and no Qt dependency."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

import pytest

from frpdf.__main__ import main
from frpdf.cli import TOOL_COMMANDS, ToolCommand
from frpdf.core.tools.models import Progress, Spec, ToolResult


def _configure_copy(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("source", type=Path)
    parser.add_argument("-o", "--output", required=True, type=Path)


def _copy_spec(args: argparse.Namespace) -> Spec:
    return Spec(inputs=(args.source,), output=args.output)


def _copy_file(spec: Spec, progress: Progress) -> ToolResult:
    progress.update(0, 1, "开始")
    spec.output.write_bytes(spec.inputs[0].read_bytes())
    progress.update(1, 1, "完成")
    return ToolResult(outputs=(spec.output,))


def test_cli_help_is_available_from_module() -> None:
    environment = dict(os.environ, PYTHONUTF8="1")
    result = subprocess.run(
        [sys.executable, "-m", "frpdf", "cli", "--help"],
        capture_output=True,
        encoding="utf-8",
        env=environment,
        check=False,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert all(name in result.stdout for name in ("merge", "split", "compress", "to-excel"))


def test_cli_help_does_not_import_qt() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from frpdf.__main__ import main\n"
            "import sys\n"
            "try:\n"
            "    main(['cli', '--help'])\n"
            "except SystemExit as exc:\n"
            "    assert not any(name.startswith('PySide6') for name in sys.modules)\n"
            "    assert exc.code == 0\n",
        ],
        capture_output=True,
        check=False,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr.decode(errors="replace")


def test_pending_command_has_an_explicit_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delitem(TOOL_COMMANDS, "to-word", raising=False)
    with pytest.raises(SystemExit) as error:
        main(["cli", "to-word"])
    assert error.value.code == 2
    assert "工具 to-word 尚未实现" in capsys.readouterr().err


def test_registered_command_uses_a_spawn_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "原文.pdf"
    output = tmp_path / "合并.pdf"
    source.write_bytes(b"sample payload")
    monkeypatch.setitem(
        TOOL_COMMANDS, "merge", ToolCommand(_configure_copy, _copy_spec, _copy_file)
    )

    assert main(["cli", "merge", str(source), "-o", str(output)]) == 0
    lines = capsys.readouterr()
    assert lines.out.splitlines() == [str(output)]
    assert "[0/1] 开始" in lines.err
    assert "[1/1] 完成" in lines.err
    assert output.read_bytes() == b"sample payload"


def test_cli_reports_worker_errors_and_keeps_destination_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    output = tmp_path / "missing-result.pdf"
    monkeypatch.setitem(
        TOOL_COMMANDS, "merge", ToolCommand(_configure_copy, _copy_spec, _copy_file)
    )
    arguments = ["cli", "merge", str(tmp_path / "missing-input.pdf"), "-o", str(output)]

    assert main(arguments) == 1
    assert "任务失败" in capsys.readouterr().err
    assert not output.exists()
