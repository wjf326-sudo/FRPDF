"""Locations for application state on desktop systems."""

from __future__ import annotations

import os
from pathlib import Path


def app_data_directory() -> Path:
    """Return the current user's FRPDF state directory."""
    if os.name == "nt":
        local = os.environ.get("LOCALAPPDATA")
        base = Path(local) if local else Path.home() / "AppData" / "Local"
    else:
        state = os.environ.get("XDG_STATE_HOME")
        base = Path(state) if state else Path.home() / ".local" / "state"
    return base / "FRPDF"


def log_directory() -> Path:
    """Return the current user's FRPDF log directory."""
    return app_data_directory() / "logs"
