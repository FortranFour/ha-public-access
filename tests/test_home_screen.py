"""A link added to a phone's Home Screen is that link, not Home Assistant."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

_ROOT = Path(__file__).parents[1] / "custom_components" / "public_access"
_SPEC = importlib.util.spec_from_file_location("mirror_core_app", _ROOT / "mirror_core.py")
core = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(core)

# The head of Home Assistant's own page, as its frontend ships it.
INDEX = (
    '<!DOCTYPE html><html><head><title>Home Assistant</title><meta charset="utf-8">'
    '<link rel="manifest" href="/manifest.json" crossorigin="use-credentials"><link rel="icon" href="/static/icons/favicon.ico">'
    '<link rel="modulepreload" href="/frontend_latest/core.js" crossorigin="use-credentials">'
    '<link rel="mask-icon" href="/static/icons/mask-icon.svg" color="#18bcf2">'
    '<link rel="apple-touch-icon" href="/static/icons/favicon-apple-180x180.png">'
    '<meta name="apple-itunes-app" content="app-id=1099568401"><meta name="apple-mobile-web-app-capable" content="yes">'
    '<meta name="apple-mobile-web-app-title" content="Home Assistant"><meta name="msapplication-config" content="/x.xml">'
    '<meta name="application-name" content="Home Assistant"><meta name="theme-color" content="#2980b9">'
    "</head><body><link rel=icon><home-assistant></home-assistant></body></html>"
)


def _page(name="Elm Neighborhood", short="Elm"):
    return core.assemble_page(INDEX, "elm", app=(name, short))


def test_home_assistants_own_app_is_gone():
    head = _page().split("</head>")[0]
    for own in ("/manifest.json", "favicon", "mask-icon", "apple-itunes-app", "/x.xml", ">Home Assistant<", '"Home Assistant"'):
        assert own not in head, own


def test_what_the_page_needs_stays():
    page = _page()
    for kept in ("/frontend_latest/core.js", 'charset="utf-8"', "apple-mobile-web-app-capable", "theme-color", "<body><link rel=icon>"):
        assert kept in page, kept


def test_the_link_has_its_own_name_and_icon():
    page = _page()
    assert "<title>Elm Neighborhood</title>" in page
    assert '<link rel="manifest" href="/elm/app.webmanifest">' in page
    assert 'rel="apple-touch-icon" href="/elm/app-icon-180.png"' in page
    assert 'name="apple-mobile-web-app-title" content="Elm"' in page


def test_a_name_cannot_write_into_the_page():
    page = _page('"><script>x</script>', "'\"<b>")
    assert "<script>x" not in page and "<b>" not in page


def test_the_manifest_opens_the_link():
    manifest = core.app_manifest("elm", "Elm Neighborhood", "Elm", "#1b1c1e")
    assert (manifest["name"], manifest["short_name"]) == ("Elm Neighborhood", "Elm")
    assert manifest["start_url"] == manifest["scope"] == manifest["id"] == "/elm"
    assert manifest["background_color"] == "#1b1c1e"
    assert core.app_manifest("elm", "S", "", "red;")["background_color"] == "#ffffff"
    assert core.app_manifest("elm", "S", "")["short_name"] == "S"


def test_every_icon_named_is_shipped():
    pytest.importorskip("homeassistant")
    from custom_components.public_access import assets

    icons = assets._read_icons()
    assert set(icons) == set(assets.ICONS)
    assert all(data.startswith(b"\x89PNG") for data in icons.values())
    named = [i["src"].removeprefix("/elm/") for i in core.app_manifest("elm", "S", "")["icons"]]
    named += ["app-icon-48.png", "app-icon-180.png"]
    assert set(named) == set(icons)


@pytest.mark.parametrize("options,expected", [
    ({"title": "Elm Neighborhood", "short_name": "  Elm "}, ("Elm Neighborhood", "Elm")),
    ({"title": "Elm Neighborhood"}, ("Elm Neighborhood", "Elm Neighborhood")),
    ({}, ("Live", "Live")),
])
def test_names_come_from_the_link(options, expected):
    pytest.importorskip("homeassistant")
    from custom_components.public_access.coordinator import PublicDashboardCoordinator as Coordinator

    link = SimpleNamespace(
        options=options, public_title=options.get("title"), panels=[SimpleNamespace(title="Live")]
    )
    assert Coordinator.app_names.fget(link) == expected


async def _get(route, link=None):
    from custom_components.public_access import assets, view

    assets._ICONS.update(assets._read_icons())
    page = SimpleNamespace(
        _options={"loading_background": ""}, public_path="elm",
        _coordinator=SimpleNamespace(app_names=("Elm Neighborhood", "Elm")),
    )
    return await _view_class(view)._serve_page(page, None, route)


def _view_class(view):
    return next(c for c in vars(view).values() if isinstance(c, type) and hasattr(c, "_serve_page"))


def test_the_addresses_answer():
    pytest.importorskip("homeassistant")
    import asyncio

    manifest = asyncio.run(_get("app.webmanifest"))
    assert manifest.content_type == "application/manifest+json"
    assert json.loads(manifest.text)["start_url"] == "/elm"
    icon = asyncio.run(_get("app-icon-192.png"))
    assert icon.content_type == "image/png" and icon.body.startswith(b"\x89PNG")
