"""Monitor enumeration for the control window and the second screen.

The audio side of the app deals in small :class:`~livecue.audio.devices.DeviceInfo`
records rather than raw PortAudio dicts; this is the same idea for monitors, so
:mod:`livecue.ui.main_window` can drive the screen dropdowns exactly the way it
drives the output-device dropdown.

Screens are remembered **by name**, never by position in the list.  Unplugging a
projector mid-show renumbers everything Qt reports, and a saved index would then
quietly point at the operator's own monitor -- which is the one screen the
audience must never see.

Not every platform fills in a name (Qt's offscreen backend leaves it empty, and
some drivers do too), so a screen with no name of its own gets a stable stand-in
built from its position and size.  Everything here goes through :func:`screen_key`
so the dropdown, the saved setting and the lookup always agree.
"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtGui import QGuiApplication

__all__ = [
    "ScreenInfo",
    "list_screens",
    "find_screen",
    "default_main_screen",
    "default_display_screen",
    "screen_for_name",
    "screen_key",
]


@dataclass(frozen=True)
class ScreenInfo:
    index: int
    name: str
    width: int
    height: int
    is_primary: bool

    @property
    def label(self) -> str:
        """Dropdown label, e.g. ``1 · 1920×1080 · หลัก``."""
        parts = [f"{self.index + 1}", f"{self.width}×{self.height}"]
        if self.is_primary:
            parts.append("หลัก")
        return "  ·  ".join(parts)


def _screens() -> list:
    app = QGuiApplication.instance()
    return list(app.screens()) if app is not None else []


def screen_key(screen) -> str:
    """Return a stable identifier for ``screen``.

    Qt's own name where there is one, otherwise geometry -- which survives
    reordering just as well and is all we need to tell two monitors apart.
    """
    if screen is None:
        return ""
    name = screen.name()
    if name:
        return str(name)
    geometry = screen.geometry()
    return (f"@{geometry.x()},{geometry.y()}"
            f" {geometry.width()}x{geometry.height()}")


def list_screens() -> list[ScreenInfo]:
    """Return every connected monitor, in Qt's order (primary is not moved)."""
    primary = QGuiApplication.primaryScreen()
    result: list[ScreenInfo] = []
    for i, screen in enumerate(_screens()):
        geometry = screen.geometry()
        result.append(ScreenInfo(
            index=i,
            name=screen_key(screen),
            width=geometry.width(),
            height=geometry.height(),
            is_primary=screen is primary,
        ))
    return result


def screen_for_name(name: str | None):
    """Return the ``QScreen`` with this name, or ``None`` if it is gone."""
    if not name:
        return None
    for screen in _screens():
        if screen_key(screen) == name:
            return screen
    return None


def find_screen(name: str | None) -> ScreenInfo | None:
    """Resolve a saved screen *name* back to a current record, or ``None``."""
    if not name:
        return None
    for info in list_screens():
        if info.name == name:
            return info
    return None


def default_main_screen() -> str | None:
    """Name of the screen the control window should sit on: the primary one."""
    primary = QGuiApplication.primaryScreen()
    if primary is not None:
        return screen_key(primary)
    screens = list_screens()
    return screens[0].name if screens else None


def default_display_screen() -> str | None:
    """Name of the screen the audience should see: the first non-primary one.

    With only one monitor connected this returns that monitor, and the display
    window opens windowed rather than fullscreen so the operator can still reach
    the controls (see :class:`~livecue.ui.display_window.DisplayWindow`).
    """
    screens = list_screens()
    for info in screens:
        if not info.is_primary:
            return info.name
    return screens[0].name if screens else None
