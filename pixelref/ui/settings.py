"""QSettings-backed settings for the desktop app."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QSettings

from ..core import paths
from ..core.settings import MemorySettings, Settings, convert

# The user's plugin choices (approvals, sources, publishers…), shared with tools that don't run the app.
PLUGIN_KEYS = ("plugins/disabled", "plugins/enabled", "plugins/trust", "plugins/publishers", "plugins/sources",
               "plugins/resolved", "plugins/monitor")


def snapshot() -> MemorySettings:
    """In-memory settings holding a copy of all the user's settings: a run that reads them (the
    render command) and changes nothing the user keeps, recent files and colour settings included."""
    copy = MemorySettings()
    real = QtSettings().qsettings
    for key in real.allKeys():
        copy.setValue(key, real.value(key))
    return copy


def plugin_choices() -> MemorySettings:
    """In-memory settings holding a copy of the user's plugin choices: batch mode and the docs
    tools load the same plugins as the app, and never write the user's settings."""
    settings = MemorySettings()
    real = QtSettings()
    for key in PLUGIN_KEYS:
        if real.contains(key):
            settings.setValue(key, real.value(key))
    return settings


class QtSettings(Settings):
    """User settings stored by Qt (registry on Windows, plist/ini elsewhere).

    Uses ``QSettings.defaultFormat()`` on purpose: the tests switch the default
    format to INI files in a temporary folder so they never touch the user's
    real settings.
    """

    def __init__(self) -> None:
        portable = paths.portable()  # fully portable mode: an INI file beside the program
        try:
            if portable is not None:
                portable.settings_file.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            portable = None  # read-only location: settings fall back to the usual per-user place
        if portable is not None:
            self._qsettings = QSettings(str(portable.settings_file), QSettings.IniFormat)
        else:
            self._qsettings = QSettings(QSettings.defaultFormat(), QSettings.UserScope, "pixelRef", "pixelRef")

    @property
    def qsettings(self) -> QSettings:
        return self._qsettings

    def value(self, key: str, default: Any = None, type: type | None = None) -> Any:  # noqa: A002
        if type is not None and type in (bool, int, float, str):
            return self._qsettings.value(key, default, type=type)
        value = self._qsettings.value(key, default)
        if type is list:
            if value is None or value == "":
                return [] if default is None else list(default)
            return [value] if isinstance(value, str) else list(value)
        return convert(value, type)

    def setValue(self, key: str, value: Any) -> None:  # noqa: N802
        self._qsettings.setValue(key, value)

    def remove(self, key: str) -> None:
        self._qsettings.remove(key)

    def contains(self, key: str) -> bool:
        return self._qsettings.contains(key)

    def sync(self) -> None:
        self._qsettings.sync()
