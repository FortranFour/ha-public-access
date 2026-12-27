"""Static assets, read off the event loop.

Home Assistant runs everything on one event loop, so reading a file while serving a
request stalls the whole instance. These files never change at runtime, so they are
read once during setup and served from memory afterwards.
"""

from __future__ import annotations

import hashlib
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
# The owner's own pictures for one link, by its address. They live under the
# configuration folder's www, not here, so an update leaves them alone.
OWN_ICONS_DIR = ("www", "public_access")
_OWN_ICONS: dict[str, dict[str, bytes]] = {}
_PNG = b"\x89PNG\r\n\x1a\n"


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


def _read_own_icons(folder: Path) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    for name in ICONS:
        try:
            picture = (folder / name).read_bytes()
        except FileNotFoundError:
            continue
        except OSError as err:
            _LOGGER.warning("Could not read the icon %s: %s", folder / name, err)
            continue
        if picture.startswith(_PNG):
            out[name] = picture
        else:
            _LOGGER.warning("%s is not a PNG picture, so it is not used", folder / name)
    return out


async def async_preload(hass: HomeAssistant, public_path: str | None = None) -> None:
    """Read the bundled assets, and the link's own icons if it has any."""
    _CACHE.update(await hass.async_add_executor_job(_read_bundled))
    _ICONS.update(await hass.async_add_executor_job(_read_icons))
    if public_path:
        folder = Path(hass.config.path(*OWN_ICONS_DIR, public_path))
        _OWN_ICONS[public_path] = await hass.async_add_executor_job(_read_own_icons, folder)


def icon(name: str, public_path: str | None = None) -> bytes | None:
    """One of the app icons, from memory; nothing for any other name. A link's
    own picture comes before the bundled one."""
    return _OWN_ICONS.get(public_path, {}).get(name) or _ICONS.get(name)


def icon_version(public_path: str) -> str:
    """A short name for the pictures a link has now; other pictures, another name."""
    digest = hashlib.sha256()
    for name in ICONS:
        digest.update(icon(name, public_path) or b"")
    return digest.hexdigest()[:10]


def get(name: str) -> str:
    """A bundled asset, from memory."""
    return _CACHE.get(name, "")


def mirror_core() -> ModuleType:
    """Mirror mode's frontend glue (mirror_core.py, shipped with the integration)."""
    return _mirror_core
