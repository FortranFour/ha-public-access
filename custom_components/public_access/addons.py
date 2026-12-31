"""Which card add-ons a link needs.

Home Assistant tells every page to load every custom card there is. A visitor's
page needs only those its cards come from; the rest cost time on a phone and
name, with their versions, things the page has nothing to do with.

What is worked out here only decides what a page is told to load. It is no
protection: the files themselves are as public as Home Assistant makes them.
When in doubt more is loaded, not less, so that no card goes missing.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from pathlib import Path
from urllib.parse import urlsplit

_CARD = re.compile(r"custom:([A-Za-z][\w-]*)")
_ICON = re.compile(r"([a-z][a-z0-9]{1,15}):[a-z0-9][a-z0-9-]*")
# Icons that need no add-on, and what else is written like one.
_BUILT_IN = frozenset({"mdi", "hass", "custom", "http", "https", "energy", "frigate"})
# These draw no card of their own: they style, or extend, everybody else's.
_ALWAYS = re.compile(r"/(?:uix|card-mod|card_mod|lovelace-card-mod)[/.]", re.I)


def card_names(strings: Iterable[str]) -> frozenset[str]:
    """The custom cards, rows and features named in a dashboard."""
    return frozenset(m.group(1) for s in strings if (m := _CARD.fullmatch(s)))


def own_icons(strings: Iterable[str]) -> bool:
    """Does the dashboard use icons that come from an add-on?"""
    return any((m := _ICON.fullmatch(s)) and m.group(1) not in _BUILT_IN for s in strings)


def files_for(config: Path, url: str) -> tuple[Path | None, list[Path]]:
    """The file behind an add-on's address, and the scripts beside it (some
    add-ons are a small script that fetches the rest)."""
    path = urlsplit(url).path
    if ".." in path:
        return None, []
    if path.startswith("/local/"):
        file = config / "www" / path.removeprefix("/local/")
    elif path.startswith("/hacsfiles/"):
        file = config / "www" / "community" / path.removeprefix("/hacsfiles/")
    else:
        # Served by an integration, from wherever it keeps it.
        name = path.rsplit("/", 1)[-1]
        file = next(iter(sorted((config / "custom_components").glob(f"*/**/{name}"))), None) if name else None
    if file is None or not file.is_file():
        return None, []
    beside = sorted(file.parent.glob("*.js")) if "community" in file.parts else []
    return file, [f for f in beside if f != file]


def _read(file: Path) -> str:
    try:
        return file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def choose(
    urls: Iterable[str],
    names: Iterable[str],
    icons: bool,
    find: Callable[[str], tuple[Path | None, list[Path]]],
) -> tuple[frozenset[str] | None, list[str]]:
    """The addresses to load, and the cards no add-on was found for. With one
    such card the first is None: everything is loaded, as without this."""
    urls = list(dict.fromkeys(urls))
    texts: dict[str, str] = {}
    beside: dict[str, list[Path]] = {}
    wanted: set[str] = set()
    for url in urls:
        file, others = find(url)
        if file is None or _ALWAYS.search(urlsplit(url).path):
            wanted.add(url)  # nothing to judge it by, or a styler
        texts[url] = _read(file) if file is not None else ""
        beside[url] = others
        if icons and "customIcon" in texts[url]:
            wanted.add(url)

    missing: list[str] = []
    for name in sorted(names):
        tag = re.escape(name)
        defines = re.compile(rf"""(?:define|customElement)\w*\(\s*["'`]{tag}["'`]""")
        quoted = re.compile(rf"""["'`](?:ll-strategy-[a-z]+-)?{tag}["'`]""")
        # Some add-ons put their cards' names together from a common first
        # part, so the whole name is nowhere in them (mushroom-...).
        first = name.split("-", 1)[0].lower()
        named = {u for u in urls if len(first) > 3 and first in urlsplit(u).path.lower()}
        found = {u for u in urls if defines.search(texts[u])}
        if not found:
            mentions = {u for u in urls if quoted.search(texts[u])}
            found = mentions & named
            if not found:
                chunks = {u for u in urls if any(quoted.search(_read(f)) for f in beside[u])}
                found = mentions | named | chunks
        if not found:
            missing.append(name)
        wanted |= found
    return (None if missing else frozenset(wanted)), missing
