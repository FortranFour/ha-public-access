"""A link loads the add-ons its cards come from, and everything when unsure."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_ROOT = Path(__file__).parents[1] / "custom_components" / "public_access"
_SPEC = importlib.util.spec_from_file_location("addons_alone", _ROOT / "addons.py")
addons = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(addons)


@pytest.fixture
def config(tmp_path):
    for name, text in {
        "www/community/stack-in-card/stack-in-card.js": 'customElements.define("stack-in-card",A)',
        "www/community/lovelace-mushroom/mushroom.js": "const p='mushroom';define(`${p}-title-card`)",
        "www/community/editor/editor.js": '["mushroom-title-card","stack-in-card"]',
        "www/community/camera/camera.js": "import('./chunk-1.js')",
        "www/community/camera/chunk-1.js": 'x("big-camera-card")',
        "www/icons.js": "window.customIcons={}",
        "www/lock.js": 'customElements.define("lock-card",B)',
        "custom_components/tides/www/tide-card.js": "customElements.define('tide-card',C)",
        "custom_components/uix/uix.js": "1",
        "custom_components/remote/remote.js": "2",
    }.items():
        file = tmp_path / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
    return tmp_path


URLS = [
    "/hacsfiles/stack-in-card/stack-in-card.js?hacstag=1", "/local/community/lovelace-mushroom/mushroom.js",
    "/local/community/editor/editor.js", "/local/community/camera/camera.js", "/local/icons.js?v=2",
    "/local/lock.js", "/tides_static/tide-card.js?v=1", "/uix/uix.js?v=10", "/remote.js",
]


def _choose(config, *names, icons=False):
    return addons.choose(URLS, names, icons, lambda url: addons.files_for(config, url))


def test_only_what_the_cards_come_from(config):
    wanted, missing = _choose(config, "stack-in-card", "tide-card")
    assert wanted == {URLS[0], URLS[6], URLS[7]} and missing == []


def test_a_name_put_together_in_the_add_on(config):
    wanted, _ = _choose(config, "mushroom-title-card")
    assert URLS[1] in wanted and URLS[5] not in wanted


def test_an_add_on_in_pieces(config):
    assert URLS[3] in _choose(config, "big-camera-card")[0]


def test_an_unknown_card_loads_everything(config):
    assert _choose(config, "stack-in-card", "nowhere-card") == (None, ["nowhere-card"])


def test_icons_and_files_not_found(config):
    assert URLS[4] not in _choose(config, "lock-card")[0]
    assert URLS[4] in _choose(config, "lock-card", icons=True)[0]
    wanted, _ = addons.choose(["/gone.js"], [], False, lambda url: addons.files_for(config, url))
    assert wanted == {"/gone.js"}
    assert addons.files_for(config, "/local/../secrets.yaml") == (None, [])


def test_names_from_a_dashboard():
    strings = {"custom:stack-in-card", "mdi:wave", "phu:lamp", "see custom:not-this one", "https://a.b"}
    assert addons.card_names(strings) == {"stack-in-card"}
    assert addons.own_icons(strings) and not addons.own_icons({"mdi:wave", "sensor.a"})


@pytest.mark.parametrize("running", [False, True])
def test_the_owner_is_told_once_everything_has_started(monkeypatch, caplog, running):
    """A page open during a restart comes back before some cards are in place."""
    import asyncio
    from types import SimpleNamespace

    pytest.importorskip("homeassistant")
    from custom_components.public_access import addons as real, coordinator as module

    listed = ["/other.js"]

    async def urls(_hass):
        return list(listed)

    async def job(call, *args):
        return call(*args)

    async def access():
        return None

    monkeypatch.setattr(module.ha_data, "async_addon_urls", urls)
    monkeypatch.setattr(real, "card_names", lambda _s: ("sea-card",))
    monkeypatch.setattr(real, "own_icons", lambda _s: False)
    monkeypatch.setattr(real, "choose", lambda found, names, icons, files: ({"/sea.js"}, []) if "/sea.js" in found else (None, ["sea-card"]))
    hass = SimpleNamespace(is_running=running, config=SimpleNamespace(path=lambda: "/config"), async_add_executor_job=job)
    link = SimpleNamespace(options={module.CONF_USED_ADDONS: True}, hass=hass, async_access=access, _strings=set(), public_path="sea", _addons=None, _addons_for=None)
    work = lambda: asyncio.new_event_loop().run_until_complete(module.PublicDashboardCoordinator.async_addons(link))  # noqa: E731
    work()
    assert link._addons is None  # Everything is loaded meanwhile.
    assert ("loads every card add-on" in caplog.text) is running
    if not running:
        hass.is_running = True
        work()  # Still missing once started: now it is said.
        assert "loads every card add-on" in caplog.text
    listed.append("/sea.js")
    work()
    assert link._addons == {"/sea.js"}
