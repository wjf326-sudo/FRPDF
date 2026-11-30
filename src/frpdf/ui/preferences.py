"""Read and write desktop preferences alongside the recent-file list."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QSettings

COMPRESSION_PRESETS = ("recommended", "lossless", "strong")
RENDER_QUALITIES = ("performance", "balanced", "high")
THEMES = ("system", "light", "dark")

_SAVE_DIRECTORY = "preferences/saveDirectory"
_COMPRESSION = "preferences/compressionPreset"
_RENDER_QUALITY = "preferences/renderQuality"
_THEME = "preferences/theme"


@dataclass(frozen=True, slots=True)
class Preferences:
    """Defaults for document output, reading and application appearance."""

    save_directory: Path | None = None
    compression_preset: str = "recommended"
    render_quality: str = "balanced"
    theme: str = "system"


def available_directory(path: Path | None) -> Path | None:
    """Return an absolute folder if it can still be used for output suggestions."""
    try:
        if path is not None and path.is_absolute() and path.is_dir():
            return path
    except (OSError, ValueError):
        pass
    return None


def _choice(settings: QSettings, key: str, choices: tuple[str, ...], default: str) -> str:
    value = settings.value(key, default)
    return value if isinstance(value, str) and value in choices else default


def read_preferences(settings: QSettings) -> Preferences:
    """Load known values and use defaults for missing or obsolete options."""
    value = settings.value(_SAVE_DIRECTORY, "")
    directory = Path(value) if isinstance(value, str) and value else None
    if directory is not None and not directory.is_absolute():
        directory = None
    return Preferences(
        save_directory=directory,
        compression_preset=_choice(settings, _COMPRESSION, COMPRESSION_PRESETS, "recommended"),
        render_quality=_choice(settings, _RENDER_QUALITY, RENDER_QUALITIES, "balanced"),
        theme=_choice(settings, _THEME, THEMES, "system"),
    )


def write_preferences(settings: QSettings, preferences: Preferences) -> bool:
    """Persist the four options and retain the old values if synchronization fails."""
    # A QSettings instance retains its first error. A fresh writer allows retrying
    # after the location becomes writable without restarting the window.
    settings = QSettings(settings.fileName(), settings.format())
    values = {
        _SAVE_DIRECTORY: str(preferences.save_directory or ""),
        _COMPRESSION: preferences.compression_preset,
        _RENDER_QUALITY: preferences.render_quality,
        _THEME: preferences.theme,
    }
    settings.sync()
    if settings.status() != QSettings.Status.NoError:
        return False
    previous = {key: settings.value(key) for key in values if settings.contains(key)}
    for key, value in values.items():
        settings.setValue(key, value)
    settings.sync()
    if settings.status() == QSettings.Status.NoError:
        return True
    for key in values:
        if key in previous:
            settings.setValue(key, previous[key])
        else:
            settings.remove(key)
    settings.sync()
    return False
