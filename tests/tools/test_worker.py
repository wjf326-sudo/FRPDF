"""Exercise the toolbox worker through real spawn, cancellation, and publication."""

from __future__ import annotations

import multiprocessing
import os
from collections.abc import Callable
from pathlib import Path
from time import monotonic, sleep

import pytest

from frpdf.core.tools.models import (
    Progress,
    ProgressUpdate,
    Spec,
    ToolCancelled,
    ToolError,
    ToolResult,
)
from frpdf.core.tools.worker import ToolTask


def _copy(spec: Spec, progress: Progress) -> ToolResult:
    progress.update(0, 1, "开始")
    spec.output.write_bytes(spec.inputs[0].read_bytes())
    progress.update(1, 1, "完成")
    return ToolResult((spec.output,), (multiprocessing.get_start_method(), str(os.getpid())))


def _batch(spec: Spec, progress: Progress) -> ToolResult:
    spec.output.mkdir()
    outputs = tuple(spec.output / f"{index}.pdf" for index in range(2))
    for path in outputs:
        path.write_bytes(b"finished")
    return ToolResult(outputs)


def _no_output(spec: Spec, progress: Progress) -> ToolResult:
    return ToolResult((), ("保留原文件",))


def _many_updates(spec: Spec, progress: Progress) -> ToolResult:
    for index in range(4096):
        progress.update(index, 4096)
    return ToolResult(())


def _returns_missing_output(spec: Spec, progress: Progress) -> ToolResult:
    return ToolResult((spec.output,))


def _fails(spec: Spec, progress: Progress) -> ToolResult:
    spec.output.write_bytes(b"partial")
    raise ToolError("合成工具故障")


def _crashes(spec: Spec, progress: Progress) -> ToolResult:
    spec.output.write_bytes(b"partial")
    for index in range(4096):
        progress.update(index, 4096, "测试进度" * 4096)
    os._exit(13)


def _cooperative(spec: Spec, progress: Progress) -> ToolResult:
    spec.output.write_bytes(b"partial")
    progress.update(1, 2, "已写入临时文件")
    until = monotonic() + 30
    while not progress.cancelled and monotonic() < until:
        sleep(0.01)
    if not progress.cancelled:
        raise RuntimeError("未收到取消事件")
    progress.update(2, 2, "取消事件已送达")
    raise ToolCancelled("任务已取消")


def _uncooperative(spec: Spec, progress: Progress) -> ToolResult:
    spec.output.write_bytes(b"partial")
    progress.update(1, 2, "已写入临时文件")
    sleep(30)
    return ToolResult((spec.output,))


def _await_completion(task: ToolTask) -> list[ProgressUpdate]:
    deadline = monotonic() + 15
    updates = []
    while not task.finished and monotonic() < deadline:
        updates.extend(task.poll())
        sleep(0.01)
    assert task.finished, "worker did not reach a terminal state"
    return updates


def test_tool_runs_in_spawn_and_publishes_only_by_polling(tmp_path: Path) -> None:
    source = tmp_path / "输入.pdf"
    source.write_bytes(b"source bytes")
    output = tmp_path / "输出.pdf"
    with ToolTask(_copy, Spec(inputs=(source,), output=output)) as task:
        assert not output.exists()
        updates = _await_completion(task)
        assert task.error is None
        assert task.result is not None
        assert task.result.outputs == (output,)
        assert task.result.messages[0] == "spawn"
        assert int(task.result.messages[1]) != os.getpid()
        assert task.poll() == []
        task.cancel()
        assert not task.cancelled
    assert updates == [ProgressUpdate(0, 1, "开始"), ProgressUpdate(1, 1, "完成")]
    assert output.read_bytes() == source.read_bytes() == b"source bytes"
    assert not list(tmp_path.glob(".frpdf-*"))


def test_worker_publishes_an_entire_output_directory(tmp_path: Path) -> None:
    output = tmp_path / "输出"
    with ToolTask(_batch, Spec(inputs=(), output=output)) as task:
        _await_completion(task)
        assert task.error is None
        assert task.result == ToolResult((output / "0.pdf", output / "1.pdf"))
    assert {path.read_bytes() for path in output.iterdir()} == {b"finished"}
    assert not list(tmp_path.glob(".frpdf-*"))


def test_worker_no_output_result_preserves_an_existing_target(tmp_path: Path) -> None:
    output = tmp_path / "existing.pdf"
    output.write_bytes(b"existing")
    with ToolTask(_no_output, Spec(inputs=(), output=output, overwrite=True)) as task:
        _await_completion(task)
        assert task.error is None
        assert task.result == ToolResult((), ("保留原文件",))
    assert output.read_bytes() == b"existing"
    assert not list(tmp_path.glob(".frpdf-*"))


def test_many_progress_messages_do_not_block_worker_exit(tmp_path: Path) -> None:
    with ToolTask(_many_updates, Spec(inputs=(), output=tmp_path / "unused.pdf")) as task:
        updates = _await_completion(task)
        assert task.error is None
        assert task.result == ToolResult(())
    assert updates[0].done == 0
    assert all(update.total == 4096 for update in updates)
    assert not list(tmp_path.glob(".frpdf-*"))


@pytest.mark.parametrize(
    ("run", "message"),
    [
        (_fails, "合成工具故障"),
        (_crashes, "退出码 13"),
        (_returns_missing_output, "有效的输出"),
    ],
)
def test_worker_failure_keeps_existing_target_and_removes_staging(
    tmp_path: Path, run: Callable[[Spec, Progress], ToolResult], message: str
) -> None:
    output = tmp_path / "existing.pdf"
    output.write_bytes(b"existing")
    with ToolTask(run, Spec(inputs=(), output=output, overwrite=True)) as task:
        _await_completion(task)
        assert task.error is not None and message in str(task.error)
        assert task.result is None and not task.cancelled
    assert output.read_bytes() == b"existing"
    assert not list(tmp_path.glob(".frpdf-*"))


@pytest.mark.parametrize(("run", "grace"), [(_cooperative, 2.0), (_uncooperative, 0.1)])
def test_worker_cancel_keeps_existing_target_and_removes_staging(
    tmp_path: Path, run: Callable[[Spec, Progress], ToolResult], grace: float
) -> None:
    source = tmp_path / "source.pdf"
    source.write_bytes(b"source")
    output = tmp_path / "existing.pdf"
    output.write_bytes(b"existing")
    with ToolTask(
        run, Spec(inputs=(source,), output=output, overwrite=True), cancel_grace=grace
    ) as task:
        deadline = monotonic() + 15
        while monotonic() < deadline:
            if task.poll():
                break
            sleep(0.01)
        else:
            pytest.fail("worker did not write to staging before cancellation")
        assert any(tmp_path.glob(".frpdf-*/outputs/existing.pdf"))
        started = monotonic()
        task.cancel()
        updates = _await_completion(task)
        assert monotonic() - started < 8
        assert task.cancelled and task.error is None and task.result is None
    assert any(update.message == "取消事件已送达" for update in updates) == (run is _cooperative)
    assert source.read_bytes() == b"source"
    assert output.read_bytes() == b"existing"
    assert not list(tmp_path.glob(".frpdf-*"))


def test_close_cancels_without_publishing_and_cleans_staging(tmp_path: Path) -> None:
    output = tmp_path / "output.pdf"
    with ToolTask(_uncooperative, Spec(inputs=(), output=output), cancel_grace=0.1) as task:
        assert not task.finished
    assert task.finished and task.cancelled
    assert not output.exists()
    assert not list(tmp_path.glob(".frpdf-*"))


def test_cannot_start_tool_that_targets_an_input(tmp_path: Path) -> None:
    source = tmp_path / "document.pdf"
    source.write_bytes(b"source")
    with pytest.raises(ToolError, match="输出不能覆盖输入"):
        ToolTask(_copy, Spec(inputs=(source,), output=source, overwrite=True))
    assert source.read_bytes() == b"source"
    assert not list(tmp_path.glob(".frpdf-*"))
