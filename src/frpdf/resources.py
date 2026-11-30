"""Locate resources in a checkout, wheel installation or frozen bundle."""

from __future__ import annotations

import sys
import sysconfig
from pathlib import Path


def resource_file(relative_path: str, *, checkout_path: str | None = None) -> Path | None:
    """Find an asset, optionally from a different path in the source checkout."""
    path = Path(relative_path)
    module = Path(__file__).resolve()
    bundle = getattr(sys, "_MEIPASS", None)
    installed = [module.parents[1], Path(sysconfig.get_path("data"))]
    candidates = [
        module.parents[2] / (Path(checkout_path) if checkout_path else Path("assets") / path),
        *(base / "share" / "frpdf" / path for base in installed),
        *(base / "share" / "frpdf" / path.name for base in installed),
    ]
    if bundle is not None:
        candidates.insert(0, Path(bundle) / "assets" / path)
    return next((candidate for candidate in candidates if candidate.is_file()), None)
