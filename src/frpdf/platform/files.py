"""Filesystem operations with equivalent Windows and POSIX contracts."""

from __future__ import annotations

import os
from contextlib import suppress
from pathlib import Path


def publish_new(staged: Path, target: Path) -> None:
    """Publish a staged file or directory without overwriting a destination."""
    if os.name == "nt":
        staged.rename(target)
    elif staged.is_file():
        # A same-filesystem hard link publishes a file with exclusive creation.
        os.link(staged, target)
    else:
        # Reserve the name exclusively before the rename can replace a directory.
        target.mkdir()
        reserved = target.stat()
        try:
            staged.replace(target)
        except OSError:
            with suppress(OSError):
                if os.path.samestat(reserved, target.lstat()):
                    target.rmdir()
            raise
