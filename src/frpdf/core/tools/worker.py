"""Run a PDF tool in a spawned process and publish its completed output."""

from __future__ import annotations

import json
import logging
import multiprocessing
import os
import traceback
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from math import isfinite
from multiprocessing.queues import Queue
from multiprocessing.synchronize import Event
from pathlib import Path
from queue import Empty, Full
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from types import TracebackType
from typing import Self

from frpdf.core.tools.models import (
    Progress,
    ProgressUpdate,
    Spec,
    ToolCancelled,
    ToolError,
    ToolResult,
)
from frpdf.core.tools.output import ensure_distinct_output, publish_result

logger = logging.getLogger(__name__)

_PROGRESS_BATCH = 128
_MAX_PROGRESS_BYTES = 320
_FORCE_KILL_DELAY = 0.5


@dataclass(frozen=True, slots=True)
class _Outcome:
    result: ToolResult | None = None
    error: str | None = None
    details: str = ""
    cancelled: bool = False


class _ProcessProgress:
    def __init__(self, messages: Queue, cancellation: Event) -> None:
        self._messages = messages
        self._cancellation = cancellation

    @property
    def cancelled(self) -> bool:
        return self._cancellation.is_set()

    def update(self, done: int, total: int, message: str = "") -> None:
        # Keep queue records small enough for one atomic pipe write.
        message = message.encode("utf-8", errors="replace")[:_MAX_PROGRESS_BYTES].decode(
            "utf-8", errors="ignore"
        )
        try:
            self._messages.put_nowait(ProgressUpdate(done, total, message))
        except Full:
            # An outstanding progress report suffices while the caller catches up.
            pass


def _run_tool[ToolSpec: Spec](
    run: Callable[[ToolSpec, Progress], ToolResult],
    spec: ToolSpec,
    outcome_path: Path,
    messages: Queue,
    cancellation: Event,
) -> None:
    # Keep the CLI output paths free of PyMuPDF's optional layout package notice.
    os.environ["PYMUPDF_SUGGEST_LAYOUT_ANALYZER"] = "0"
    try:
        if cancellation.is_set():
            raise ToolCancelled("任务已取消")
        result = run(spec, _ProcessProgress(messages, cancellation))
        if not isinstance(result, ToolResult):
            raise ToolError("工具返回了无效的结果")
        outcome = _Outcome(result=result)
    except ToolCancelled:
        outcome = _Outcome(cancelled=True)
    except Exception as error:
        outcome = _Outcome(error=str(error) or type(error).__name__, details=traceback.format_exc())
    # A split may produce thousands of paths. Keep the terminal result off the pipe.
    pending = outcome_path.with_suffix(".tmp")
    pending.write_text(json.dumps(asdict(outcome), default=os.fspath), encoding="utf-8")
    pending.replace(outcome_path)


def _fetch_outcome(path: Path) -> _Outcome:
    if not path.is_file():
        raise ToolError("工具子进程未返回结果")
    outcome = json.loads(path.read_text(encoding="utf-8"))
    result = outcome.pop("result")
    if result is not None:
        result = ToolResult(
            tuple(Path(output) for output in result["outputs"]), tuple(result["messages"])
        )
    return _Outcome(result=result, **outcome)


class ToolTask:
    """Start a worker now and poll its progress from the caller's event loop.

    Only the caller publishes output, after the worker has exited successfully.
    Own the task in a context manager or call close when abandoning it.
    """

    def __init__[ToolSpec: Spec](
        self,
        run: Callable[[ToolSpec, Progress], ToolResult],
        spec: ToolSpec,
        *,
        cancel_grace: float = 1.0,
    ) -> None:
        if not isfinite(cancel_grace) or cancel_grace < 0:
            raise ValueError("取消等待时间必须为有限非负数")
        spec = replace(
            spec,
            inputs=tuple(Path(os.path.abspath(path)) for path in spec.inputs),
            output=Path(os.path.abspath(spec.output)),
        )
        ensure_distinct_output(spec)
        if not spec.output.name:
            raise ToolError("输出位置不能是文件系统根目录")
        self.result: ToolResult | None = None
        self.error: ToolError | None = None
        self.cancelled = False
        self.finished = False
        self._spec = spec
        self._cancel_grace = cancel_grace
        self._cancel_deadline: float | None = None
        self._kill_deadline: float | None = None
        self._ipc_error: ToolError | None = None

        context = multiprocessing.get_context("spawn")
        self._cancellation = context.Event()
        self._messages = context.Queue(maxsize=_PROGRESS_BATCH)
        try:
            self._staging = TemporaryDirectory(prefix=".frpdf-", dir=spec.output.parent)
            stage = Path(self._staging.name)
            outputs = stage / "outputs"
            outputs.mkdir()
        except OSError as error:
            self._messages.close()
            if hasattr(self, "_staging"):
                self._staging.cleanup()
            raise ToolError(f"无法创建工具临时目录：{error}") from error
        self._staged_output = outputs / spec.output.name
        self._outcome_path = stage / "result.json"
        self._process = context.Process(
            target=_run_tool,
            args=(
                run,
                replace(spec, output=self._staged_output),
                self._outcome_path,
                self._messages,
                self._cancellation,
            ),
            daemon=True,
        )
        try:
            self._process.start()
        except BaseException as error:
            if self._process.pid is not None:
                self.close()
            else:
                self._process.close()
                self._messages.close()
                self._staging.cleanup()
            if not isinstance(error, Exception):
                raise
            raise ToolError(f"无法启动工具子进程：{error}") from error

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback_: TracebackType | None,
    ) -> None:
        self.close()

    def cancel(self) -> None:
        """Request cancellation and start the grace period for the worker to exit."""
        if not self.finished and self._cancel_deadline is None:
            self._cancel_deadline = monotonic() + self._cancel_grace
            self._cancellation.set()

    def _stop_unresponsive_worker(self) -> None:
        if self._process.exitcode is not None:
            return
        now = monotonic()
        if self._kill_deadline is not None:
            if now >= self._kill_deadline:
                self._process.kill()
                self._kill_deadline = float("inf")
        elif self._ipc_error or self._cancel_deadline is not None and now >= self._cancel_deadline:
            self._process.terminate()
            self._kill_deadline = now + _FORCE_KILL_DELAY

    def _read_updates(self) -> tuple[list[ProgressUpdate], bool]:
        updates: list[ProgressUpdate] = []
        for _ in range(_PROGRESS_BATCH):
            try:
                message = self._messages.get_nowait()
            except Empty:
                return updates, True
            except (EOFError, OSError) as error:
                self._ipc_error = ToolError(f"无法读取工具子进程状态：{error}")
                return updates, True
            updates.append(message)
        return updates, False

    def poll(self) -> list[ProgressUpdate]:
        """Return available updates and publish a successful terminal result."""
        if self.finished:
            return []
        self._stop_unresponsive_worker()
        if self._kill_deadline is not None or self._process.exitcode not in (None, 0):
            # The queue may contain an incomplete record after an abnormal exit.
            updates, drained = [], True
        else:
            updates, drained = self._read_updates()
        exitcode = self._process.exitcode
        if exitcode is not None and drained:
            if exitcode == 0 and self._kill_deadline is None:
                # The final message can arrive between the initial read and process exit.
                final_updates, drained = self._read_updates()
                updates.extend(final_updates)
            if drained:
                self._finish(exitcode)
        return updates

    def _finish(self, exitcode: int) -> None:
        self._process.join()
        self._process.close()
        self._messages.close()
        del self._messages, self._cancellation

        if self._cancel_deadline is not None:
            self.cancelled = True
        elif self._ipc_error is not None:
            self.error = self._ipc_error
        elif exitcode:
            self.error = ToolError(f"工具子进程异常退出（退出码 {exitcode}）")
        else:
            try:
                outcome = _fetch_outcome(self._outcome_path)
                if outcome.cancelled:
                    self.cancelled = True
                elif outcome.error is not None:
                    logger.debug("工具子进程异常详情\n%s", outcome.details)
                    self.error = ToolError(outcome.error)
                elif outcome.result is None:
                    raise ToolError("工具没有返回结果")
                else:
                    self.result = publish_result(self._spec, self._staged_output, outcome.result)
            except (KeyError, OSError, TypeError, ValueError, ToolError) as error:
                self.error = ToolError(str(error))
        try:
            self._staging.cleanup()
        except OSError as error:
            logger.warning("无法清理工具临时目录：%s", error)
            if self.result is None and self.error is None:
                self.cancelled = False
                self.error = ToolError(f"无法清理工具临时目录：{error}")
        self.finished = True

    def close(self) -> None:
        """Cancel unfinished work and wait for the worker and its staging cleanup."""
        self.cancel()
        while not self.finished:
            self.poll()
            if not self.finished:
                sleep(0.01)
