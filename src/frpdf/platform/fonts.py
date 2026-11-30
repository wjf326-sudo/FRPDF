"""Discover installed font files without depending on Qt."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

FONT_SUFFIXES = frozenset({".ttf", ".otf", ".ttc", ".otc"})
_REGISTRY_KEY = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts"


def _registered_paths(system: Path, user: Path | None) -> Iterator[Path]:
    import winreg

    for hive, primary in ((winreg.HKEY_CURRENT_USER, user), (winreg.HKEY_LOCAL_MACHINE, system)):
        try:
            with winreg.OpenKey(hive, _REGISTRY_KEY) as key:
                for index in range(winreg.QueryInfoKey(key)[1]):
                    _, value, kind = winreg.EnumValue(key, index)
                    if kind not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ) or not value:
                        continue
                    path = Path(os.path.expandvars(value))
                    if path.is_absolute():
                        yield path
                    else:
                        if primary is not None and primary != system:
                            yield primary / path
                        yield system / path
        except OSError:
            continue


def _directory_paths(directory: Path) -> Iterator[Path]:
    try:
        yield from sorted(directory.iterdir(), key=lambda path: path.name.casefold())
    except OSError:
        return


def installed_font_paths() -> tuple[Path, ...]:
    """Return Windows user and system font files, or an empty index elsewhere."""
    if os.name != "nt":
        return ()
    system = Path(os.environ.get("SystemRoot", "C:/Windows")) / "Fonts"
    user_state = os.environ.get("LOCALAPPDATA")
    user = Path(user_state) / "Microsoft" / "Windows" / "Fonts" if user_state else None
    candidates = list(_registered_paths(system, user))
    if user is not None:
        candidates.extend(_directory_paths(user))
    candidates.extend(_directory_paths(system))
    paths: dict[str, Path] = {}
    for path in candidates:
        if path.suffix.casefold() in FONT_SUFFIXES and path.is_file():
            paths.setdefault(os.path.normcase(str(path)), path)
    return tuple(paths.values())
