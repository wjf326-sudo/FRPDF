"""Verify worker outputs and publish a completed file or directory."""

from __future__ import annotations

from pathlib import Path

from frpdf.core.tools.models import Spec, ToolError, ToolResult
from frpdf.platform.files import publish_new


def ensure_distinct_output(spec: Spec) -> None:
    """Protect source paths, aliases, and destination symbolic links."""
    output = spec.output
    if output.is_symlink() or output.is_junction():
        raise ToolError("输出位置不能是符号链接")
    destination = output.resolve()
    for source in spec.inputs:
        original = source.resolve()
        if (
            destination == original
            or destination in original.parents
            or (output.is_file() and source.is_file() and source.samefile(output))
        ):
            raise ToolError("输出不能覆盖输入文件或其所在文件夹")


def _staged_files(staged: Path, result: ToolResult) -> tuple[Path, ...]:
    if staged.is_file() and not staged.is_symlink() and result.outputs == (staged,):
        return (Path(),)
    if not staged.is_dir() or staged.is_symlink() or staged.is_junction():
        raise ToolError("工具没有生成有效的输出")
    relative = tuple(path.relative_to(staged) for path in result.outputs)
    produced = list(staged.rglob("*"))
    if any(
        item.is_symlink() or item.is_junction() or not (item.is_file() or item.is_dir())
        for item in produced
    ):
        raise ToolError("工具输出包含不可发布的文件")
    files = {item.relative_to(staged) for item in produced if item.is_file()}
    if set(relative) != files or len(relative) != len(files):
        raise ToolError("工具返回的文件与实际生成的文件不一致")
    return relative


def publish_result(spec: Spec, staged: Path, result: ToolResult) -> ToolResult:
    """Atomically publish one output file or a whole output directory."""
    if not result.outputs:
        if staged.exists() or staged.is_symlink():
            raise ToolError("工具返回空结果，但仍生成了输出")
        return result
    target = spec.output
    try:
        relative = _staged_files(staged, result)
        ensure_distinct_output(spec)
        if spec.overwrite and staged.is_file():
            staged.replace(target)
        else:
            publish_new(staged, target)
    except FileExistsError as error:
        raise ToolError(f"输出已存在：{target}") from error
    except (OSError, ValueError) as error:
        raise ToolError(f"无法保存工具输出：{error}") from error
    return ToolResult(tuple(target / path for path in relative), result.messages)
