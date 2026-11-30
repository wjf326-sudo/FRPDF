"""Apply a process-local theme to FRPDF's interface."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

_ROLE = QPalette.ColorRole
_THEME_PROPERTY = "frpdfTheme"
_SYSTEM_STYLE_PROPERTY = "frpdfSystemStyle"
_SCHEMES = {"light": Qt.ColorScheme.Light, "dark": Qt.ColorScheme.Dark}
_COLORS = {
    _ROLE.Window: ("#f1f4f7", "#20262d"),
    _ROLE.WindowText: ("#172438", "#edf2f7"),
    _ROLE.Base: ("#ffffff", "#171d24"),
    _ROLE.AlternateBase: ("#e9eef4", "#2a333d"),
    _ROLE.Text: ("#172438", "#edf2f7"),
    _ROLE.Button: ("#e7ecf2", "#2d3743"),
    _ROLE.ButtonText: ("#172438", "#edf2f7"),
    _ROLE.ToolTipBase: ("#ffffff", "#2d3743"),
    _ROLE.ToolTipText: ("#172438", "#edf2f7"),
    _ROLE.Link: ("#185b9b", "#9cccff"),
    _ROLE.LinkVisited: ("#6945a2", "#d3bcff"),
    _ROLE.Highlight: ("#245788", "#2d619a"),
    _ROLE.HighlightedText: ("#ffffff", "#ffffff"),
    _ROLE.Accent: ("#245788", "#2d619a"),
    _ROLE.PlaceholderText: ("#576a7d", "#a8b4c3"),
    _ROLE.BrightText: ("#ffffff", "#ffffff"),
    _ROLE.Light: ("#ffffff", "#465362"),
    _ROLE.Midlight: ("#d4dde7", "#384552"),
    _ROLE.Mid: ("#9eacba", "#5c6c7c"),
    _ROLE.Dark: ("#68798b", "#13191f"),
    _ROLE.Shadow: ("#45576a", "#0e1319"),
}


def _explicit_palette(dark: bool) -> QPalette:
    palette = QPalette()
    for role, (light_color, dark_color) in _COLORS.items():
        palette.setColor(role, QColor(dark_color if dark else light_color))
    disabled = QColor("#94a0ad" if dark else "#69798a")
    for role in (_ROLE.WindowText, _ROLE.Text, _ROLE.ButtonText, _ROLE.PlaceholderText):
        palette.setColor(QPalette.ColorGroup.Disabled, role, disabled)
    return palette


def apply_theme(theme: str) -> None:
    """Apply light or dark UI styling, or let Qt follow the system."""
    app = QApplication.instance()
    if not isinstance(app, QApplication):
        return
    scheme = _SCHEMES.get(theme)
    selected = theme if scheme is not None else "system"
    current = app.property(_THEME_PROPERTY) or "system"
    if selected == current:
        return

    if scheme is None:
        app.styleHints().unsetColorScheme()
        system_style = app.property(_SYSTEM_STYLE_PROPERTY)
        if system_style and app.style().objectName() != system_style:
            app.setStyle(system_style)
        app.setPalette(QPalette())
    else:
        if current == "system":
            app.setProperty(_SYSTEM_STYLE_PROPERTY, app.style().objectName())
        app.styleHints().setColorScheme(scheme)
        # Fusion honors the same palette on platforms that cannot override their
        # native color scheme, including Qt's offscreen test platform.
        if app.style().objectName().casefold() != "fusion":
            app.setStyle("Fusion")
        app.setPalette(_explicit_palette(selected == "dark"))
    app.setProperty(_THEME_PROPERTY, selected)
