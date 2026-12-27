"""Static assets, read off the event loop.

Home Assistant runs everything on one event loop, so reading a file while serving a
request stalls the whole instance. These files never change at runtime, so they are
read once during setup and served from memory afterwards.
"""

from __future__ import annotations

import logging
from pathlib import Path
from types import ModuleType

from homeassistant.core import HomeAssistant

from . import mirror_core as _mirror_core

_LOGGER = logging.getLogger(__name__)

ASSETS_DIR = Path(__file__).parent / "assets"
BUNDLED = ("unavailable.html",)
# What a phone shows for a link that is added to its Home Screen.
ICONS = (
    "app-icon-48.png",
    "app-icon-180.png",
    "app-icon-192.png",
    "app-icon-512.png",
    "app-icon-maskable-512.png",
)

_CACHE: dict[str, str] = {}
_ICONS: dict[str, bytes] = {}


def _read_bundled() -> dict[str, str]:
    out: dict[str, str] = {}
    for name in BUNDLED:
        try:
            out[name] = (ASSETS_DIR / name).read_text(encoding="utf-8")
        except OSError:
            _LOGGER.error("Bundled asset %s is missing", name)
            out[name] = ""
    return out


def _read_icons() -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    for name in ICONS:
        try:
            out[name] = (ASSETS_DIR / name).read_bytes()
        except OSError:
            _LOGGER.error("Bundled asset %s is missing", name)
    return out


async def async_preload(hass: HomeAssistant) -> None:
    """Read the bundled assets."""
    _CACHE.update(await hass.async_add_executor_job(_read_bundled))
    _ICONS.update(await hass.async_add_executor_job(_read_icons))


def icon(name: str) -> bytes | None:
    """One of the app icons, from memory; nothing for any other name."""
    return _ICONS.get(name)


def get(name: str) -> str:
    """A bundled asset, from memory."""
    return _CACHE.get(name, "")


def mirror_core() -> ModuleType:
    """Mirror mode's frontend glue (mirror_core.py, shipped with the integration)."""
    return _mirror_core
