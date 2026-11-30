"""Output publication preserves existing data on conflicts and failures."""

from pathlib import Path

import pytest

from frpdf.core.tools.models import Spec, ToolError, ToolResult
from frpdf.core.tools.output import publish_result


def test_single_output_requires_explicit_overwrite(tmp_path: Path) -> None:
    staged = tmp_path / "staged.pdf"
    staged.write_bytes(b"new")
    target = tmp_path / "published.pdf"
    target.write_bytes(b"existing")
    result = ToolResult((staged,))
    with pytest.raises(ToolError, match="输出已存在"):
        publish_result(Spec(inputs=(), output=target), staged, result)
    assert target.read_bytes() == b"existing"
    assert publish_result(
        Spec(inputs=(), output=target, overwrite=True), staged, result
    ).outputs == (target,)
    assert target.read_bytes() == b"new"


def test_batch_output_requires_new_directory_and_validates_files(tmp_path: Path) -> None:
    staged = tmp_path / "staged"
    staged.mkdir()
    first, second = staged / "first.pdf", staged / "second.pdf"
    first.write_bytes(b"first")
    second.write_bytes(b"second")
    target = tmp_path / "batch"
    spec = Spec(inputs=(), output=target, overwrite=True)
    with pytest.raises(ToolError, match="不一致"):
        publish_result(spec, staged, ToolResult((first,)))
    assert not target.exists()
    target.mkdir()
    with pytest.raises(ToolError, match="输出已存在"):
        publish_result(spec, staged, ToolResult((first, second)))
    assert list(target.iterdir()) == []
    target.rmdir()
    result = publish_result(spec, staged, ToolResult((first, second)))
    assert tuple(path.read_bytes() for path in result.outputs) == (b"first", b"second")
    assert not staged.exists()


def test_existing_source_is_protected_at_publish(tmp_path: Path) -> None:
    original = tmp_path / "original.pdf"
    staged = tmp_path / "staged.pdf"
    original.write_bytes(b"source")
    staged.write_bytes(b"new")
    with pytest.raises(ToolError, match="输出不能覆盖"):
        publish_result(
            Spec(inputs=(original,), output=original, overwrite=True), staged, ToolResult((staged,))
        )
    assert original.read_bytes() == b"source"


def test_no_output_preserves_existing_target(tmp_path: Path) -> None:
    target = tmp_path / "original.pdf"
    target.write_bytes(b"original")
    staged = tmp_path / "staged.pdf"
    result = ToolResult((), ("原始文件更小",))
    assert publish_result(Spec(inputs=(target,), output=target), staged, result) == result
    assert target.read_bytes() == b"original"
