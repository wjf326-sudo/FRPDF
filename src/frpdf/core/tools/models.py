"""Serializable tool requests, progress updates, and results."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


class ToolError(RuntimeError):
    """A tool could not complete safely."""


class ToolCancelled(ToolError):
    """The caller cancelled a tool before publication."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Spec:
    """Request using only serializable options and local filesystem paths."""

    inputs: tuple[Path, ...]
    output: Path
    overwrite: bool = False


@dataclass(frozen=True, slots=True)
class ProgressUpdate:
    """Work completed, total units if known, and a short status message."""

    done: int
    total: int
    message: str = ""


@dataclass(frozen=True, slots=True)
class ToolResult:
    """Paths produced by a successful tool and any messages for the caller."""

    outputs: tuple[Path, ...]
    messages: tuple[str, ...] = ()


class Progress(Protocol):
    """Progress reporter and cancellation signal supplied to each tool."""

    @property
    def cancelled(self) -> bool:
        """Whether the caller has requested cancellation."""

    def update(self, done: int, total: int, message: str = "") -> None:
        """Report completed and total work. A total of zero indicates unknown work."""


def check_cancelled(progress: Progress) -> None:
    """Stop at a safe point if the caller requested cancellation."""
    if progress.cancelled:
        raise ToolCancelled("任务已取消")
