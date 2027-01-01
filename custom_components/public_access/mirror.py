"""Mirror mode: the real Home Assistant frontend, behind bulletproof glass.

The visitor gets Home Assistant's own frontend — the same JavaScript, the same
cards, custom cards, animations, whatever layout the owner chose — so nothing is
re-implemented and nothing is assumed. What changes is where its websocket goes:
not to Home Assistant, but to this module, which pretends to be Home Assistant
and forwards only what a read-only viewer may do.

Two independent layers make it read-only:

1. **Allowlist.** Only the message types listed below are forwarded. Service
   calls, saves, scripts, templates and everything else are answered with an
   error and never reach Home Assistant.
2. **Permissions.** The forwarded messages run as a system user in Home
   Assistant's own `system-read-only` group, so even a message that slipped past
   the allowlist would be refused by Home Assistant itself.

And reading is narrowed to what the owner published: the chosen views of one
dashboard (sanitize.publish_config), the entities written in them, and — for
pictures, video and Frigate — what policy.Access allows. A few allowed types
could read far more than a dashboard if forwarded as they are (`auth/sign_path`
signs any path, `media_source/resolve_media` opens any file, the Frigate
messages list any camera); each of those is checked here first.

No real token exists in the browser: the page seeds the frontend with a fake one,
and this endpoint accepts it because it authenticates nobody — it is public by
design.
"""

from __future__ import annotations

import json
import logging
import time
from collections import deque
from typing import Any, Callable

from aiohttp import WSMsgType, web

from homeassistant.auth.const import GROUP_ID_READ_ONLY
from homeassistant.auth.models import RefreshToken, User
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .policy import (
    CHECKED_TEMPLATE_SECONDS,
    EARTH_CARD,
    MAX_SIGN_SECONDS,
    NINER_CARDS,
    NINER_LOOKUPS,
    Access,
    listen_only_sdp,
    local_path,
    niner_items,
    niner_lookup,
)
from .sanitize import Panel, pin_default_panel, public_core_config, public_devices

_LOGGER = logging.getLogger(__name__)

from .const import MAX_PUBLIC_SESSIONS

STORAGE_VERSION = 1
STORAGE_KEY = "public_access.viewer"
VIEWER_NAME = "Public Access viewer"
LINK_TOKEN_NAME = "Public Access link "
LEGACY_TOKEN_NAME = "Public Access mirror"

# Concurrent public websocket connections, in total. The view refuses extra
# visitors before the upgrade; this is the backstop behind it.
MAX_CONNECTIONS = MAX_PUBLIC_SESSIONS
# Conditions one page may have Home Assistant watch at a time. A large
# dashboard has a few dozen; some are re-evaluated every second.
MAX_CONDITIONS = 500
# Channel Niner photographs and routes looked up for visitors, all together, and
# in how long; and how many aircraft and ships are remembered per visitor.
MAX_NINER_LOOKUPS = 120
NINER_LOOKUP_SECONDS = 600
MAX_NINER_SENT = 2000
_LOOKUPS: deque[float] = deque()

# What the frontend needs to draw a dashboard and nothing more. Every type not
# listed is refused. Types marked "filtered" are rewritten so the visitor only
# sees the entities and statistics the published views use.
ALLOWED_TYPES: frozenset[str] = frozenset(
    {
        "ping",
        "supported_features",
        "auth/current_user",
        "get_config",
        "get_services",
        "get_panels",  # rewritten: only the published dashboard exists
        "get_states",  # filtered
        "subscribe_entities",  # filtered
        "subscribe_events",  # limited to harmless event types
        "unsubscribe_events",
        "frontend/get_themes",
        "frontend/get_translations",
        "frontend/get_user_data",
        "frontend/subscribe_user_data",  # the viewer's own (empty) preferences
        "frontend/subscribe_system_data",  # a few keys only (SYSTEM_DATA_KEYS)
        "frontend/get_system_data",  # the same, asked once (the Energy dashboard does)
        "frontend/get_icons",
        "brands/access_token",  # lets the frontend fetch integration logos
        "map_tiles/access_token",  # lets map cards fetch their background tiles
        "labs/subscribe",  # experimental-feature flags
        # Deliberately absent: repairs/list_issues and persistent_notification/*
        # would leak the owner's repair issues and notifications.
        "config/area_registry/list",
        "config/floor_registry/list",
        "config/label_registry/list",
        "config/device_registry/list",  # filtered: published entities' devices, no hardware ids
        "config/entity_registry/list",  # filtered
        "config/entity_registry/list_for_display",  # filtered
        "config/entity_registry/get",  # a published entity only
        "config/entity_registry/get_entries",  # filtered
        "lovelace/config",  # rewritten: the published dashboard, the chosen views
        "lovelace/dashboards/list",  # answered here: only the published dashboard exists
        "lovelace/info",  # resource mode; the frontend asks at boot
        "lovelace/resources",  # custom cards need their JavaScript
        # render_template as it is for a template string that appears verbatim
        # in a published view (the markdown card renders its content through
        # it). A template some card assembled in the browser is read first and
        # rendered only if it can read nothing but published entities
        # (policy.assembled_template_problem), and then under watch: its
        # result is passed on only if it read published entities and nothing
        # else. Anything else could read every state and is refused.
        "render_template",
        # Whether a conditional card, or a card with a "visibility", shows:
        # since Home Assistant 2026.11 the frontend asks the server instead of
        # working it out from the states it has. Passed on only for a plain
        # comparison of published entities or a condition written in a
        # published view (policy.Access.condition_allowed); anything else
        # would answer yes-or-no questions about the whole house.
        "subscribe_condition",
        # UIX (UI eXtension): its frontend waits for this subscription before
        # it draws anything it forges (cards, badges, rows), and receives its
        # shared templates ("foundries") through it. Its messages that change
        # something (uix/set_foundry and the like) stay refused.
        "uix/connect",
        "uix/get_foundries",
        # The energy settings: only on a link that shows energy.
        "energy/get_prefs",
        "energy/info",
        "energy/validate",
        "energy/solar_forecast",
        "energy/fossil_energy_consumption",
        "recorder/info",
        "recorder/list_statistic_ids",
        "recorder/get_statistics_metadata",
        "recorder/statistics_during_period",
        "recorder/statistic_during_period",
        "history/history_during_period",  # filtered
        "history/stream",  # filtered
        "logbook/get_events",  # filtered, and without who did what
        "logbook/event_stream",  # filtered, and without who did what
        "entity/source",  # filtered: which integration a published entity is from
        "sensor/device_class_convertible_units",  # a fixed table
        "weather/convertible_units",  # a fixed table
        "weather/subscribe_forecast",  # a published entity only
        "calendar/event/subscribe",  # a published calendar only
        # Cameras: only for a camera entity on a published view.
        "camera/capabilities",
        "camera/get_prefs",
        "camera/stream",
        "camera/webrtc/get_client_config",
        "camera/webrtc/offer",
        "camera/webrtc/candidate",
        # A short-lived link to one picture or clip, and only for a path the
        # policy allows (policy.Access.path_allowed). Signing anything else
        # would hand the visitor Home Assistant's whole read API.
        "auth/sign_path",
        "media_source/resolve_media",  # only media the owner wrote into a view
        # Frigate (the Frigate integration's own messages): reading events
        # and recordings of published cameras. "frigate/event/retain" and
        # "frigate/reviews/viewed" change something and stay refused.
        "frigate/events/get",
        "frigate/events/summary",
        "frigate/events/subscribe",
        "frigate/events/unsubscribe",
        "frigate/reviews/get",
        "frigate/reviews/subscribe",
        "frigate/reviews/unsubscribe",
        "frigate/recordings/get",
        "frigate/recordings/summary",
        "frigate/ptz/info",
        # Channel Niner's live aircraft and ships: only for a card on a
        # published view, and never with where the home is (see
        # policy.Access.niner_event).
        "channel_niner/subscribe",
        "channel_niner/subscribe_ships",
        # Its lookups when a visitor taps something: only for an aircraft or a
        # ship this visitor was sent, and only so many (see _niner_lookup).
        "channel_niner/photo",
        "channel_niner/ship_photo",
        "channel_niner/route",
        # Earth & Universe: only what a card on a published view shows, and not
        # where the home is (see policy.Access.earth_answer).
        "earth_universe/card",
        "sensor/numeric_device_classes",
        "manifest/list",
        "manifest/get",
    }
)

ALLOWED_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "state_changed",
        "core_config_updated",
        "themes_updated",
        "panels_updated",
        "lovelace_updated",
        "component_loaded",
        "entity_registry_updated",
        "area_registry_updated",
    }
)

# Frontend preference stores. Forwarded, but any default_panel in them is
# rewritten to the public path (see sanitize.pin_default_panel).
FRONTEND_DATA_TYPES: frozenset[str] = frozenset(
    {
        "frontend/get_user_data",
        "frontend/subscribe_user_data",
        "frontend/subscribe_system_data",
        "frontend/get_system_data",
    }
)

CAMERA_TYPES: frozenset[str] = frozenset(
    {
        "camera/capabilities",
        "camera/get_prefs",
        "camera/stream",
        "camera/webrtc/get_client_config",
        "camera/webrtc/offer",
        "camera/webrtc/candidate",
    }
)
# Starting one of these makes Home Assistant open a live stream.
CAMERA_STREAM_TYPES: frozenset[str] = frozenset(
    {"camera/stream", "camera/webrtc/offer", "camera/webrtc/candidate"}
)
FRIGATE_ANSWER_TYPES: frozenset[str] = frozenset(
    {"frigate/events/get", "frigate/events/summary", "frigate/reviews/get"}
)
FRIGATE_PUSH_TYPES: frozenset[str] = frozenset(
    {"frigate/events/subscribe", "frigate/reviews/subscribe"}
)
LOGBOOK_TYPES: frozenset[str] = frozenset({"logbook/get_events", "logbook/event_stream"})
STATISTIC_LIST_TYPES: frozenset[str] = frozenset(
    {"recorder/list_statistic_ids", "recorder/get_statistics_metadata"}
)

# The requests Home Assistant answers more than once: after the result come
# events. Only for these is an event passed on at all, and each through the
# filter of the request it belongs to.
EVENT_SOURCES: frozenset[str] = frozenset(
    {
        "subscribe_entities",
        "subscribe_events",
        "render_template",
        "subscribe_condition",
        "frontend/subscribe_user_data",
        "frontend/subscribe_system_data",
        "labs/subscribe",
        "uix/connect",
        "history/stream",
        "logbook/event_stream",
        "weather/subscribe_forecast",
        "calendar/event/subscribe",
        "channel_niner/subscribe",
        "channel_niner/subscribe_ships",
        "camera/webrtc/offer",
        "frigate/events/subscribe",
        "frigate/reviews/subscribe",
    }
)
# Frontend system data a visitor's page may have: the frontend's own settings,
# and the Energy dashboard's when the link shows energy. Other keys hold the
# owner's choices for pages a visitor does not have.
SYSTEM_DATA_KEYS: frozenset[str] = frozenset({"core", "energy"})
# What a visitor is told when an assembled template is not answered, whatever
# the reason: it failed, it took too long, it read what is not published.
TEMPLATE_NOT_RENDERED = "Read-only public view: this template is not rendered"

# Sent by the public page itself, never by Home Assistant's frontend.
PAGE_REPORT_TYPE = "public_access/note"
PAGE_REPORT_TYPES = (PAGE_REPORT_TYPE, "public_access/page_error")  # the second: pages from before 0.14.1

# Answered with an empty, successful result rather than forwarded or refused.
QUIET_TYPES: dict[str, Any] = {
    "persistent_notification/subscribe": None,
    "repairs/list_issues": {"issues": []},
    "uix/log": None,  # a card's note for the owner's log: dropped
    # Asked by add-ons on every page they are loaded in, and no visitor's
    # business: Browser Mod registering the browser, and a remote card looking
    # through the integrations. Taken, and nothing ever comes of it.
    "browser_mod/connect": None,
    "config_entries/subscribe": None,
    # Which integrations are still starting, for the frontend's "starting up"
    # note. A visitor is told nothing; the request is simply taken.
    "subscribe_bootstrap_integrations": None,
    "subscribe_bootstrap_progress": None,
}

_connections = 0


def _token_name(link: str | None) -> str:
    return f"{LINK_TOKEN_NAME}{link}" if link else LEGACY_TOKEN_NAME


async def _async_viewer_user(hass: HomeAssistant, create: bool = True) -> User | None:
    """The read-only system user everything a visitor does runs as."""
    user = None
    if user_id := hass.data.get(STORAGE_KEY):
        user = await hass.auth.async_get_user(user_id)
    if user is None or not user.is_active:
        store: Store[dict[str, str]] = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        data = await store.async_load() or {}
        user = None
        if user_id := data.get("user_id"):
            user = await hass.auth.async_get_user(user_id)
        if user is None or not user.is_active:
            if not create:
                return None
            user = await hass.auth.async_create_system_user(
                VIEWER_NAME, group_ids=[GROUP_ID_READ_ONLY]
            )
            await store.async_save({"user_id": user.id})
            _LOGGER.info("Created the read-only viewer user %s", user.id)
        hass.data[STORAGE_KEY] = user.id
    return user


async def async_get_viewer(hass: HomeAssistant, link: str | None = None) -> tuple[User, RefreshToken]:
    """The read-only system user the mirrored connection runs as, and the
    link's own token of that user.

    Home Assistant's connection object wants a token for its audit context,
    and every link Home Assistant signs for a visitor (a picture, a clip) is
    signed under one and is good only while that token exists. So each
    public link has its own, and taking it away (``async_forget_link_token``)
    ends every signed link handed out for that public link at once.
    """
    user = await _async_viewer_user(hass)
    name = _token_name(link)
    token = next((t for t in user.refresh_tokens.values() if t.client_name == name), None)
    if token is None:
        token = await hass.auth.async_create_refresh_token(user, client_name=name)
    if link:
        # The one token all links shared before 0.8.6.
        for old in [t for t in user.refresh_tokens.values() if t.client_name == LEGACY_TOKEN_NAME]:
            await _async_remove_token(hass, old)
    return user, token


async def _async_remove_token(hass: HomeAssistant, token: RefreshToken) -> None:
    result = hass.auth.async_remove_refresh_token(token)
    if hasattr(result, "__await__"):
        await result


async def async_forget_link_token(hass: HomeAssistant, link: str) -> None:
    """End every signed link handed out for this public link: Home Assistant
    honours a signed link only while the token it was signed under exists.
    The next visitor's request makes a new token."""
    try:
        user = await _async_viewer_user(hass, create=False)
        if user is None:
            return
        name = _token_name(link)
        for token in [t for t in user.refresh_tokens.values() if t.client_name == name]:
            await _async_remove_token(hass, token)
    except Exception:  # noqa: BLE001 - the link is being closed either way
        _LOGGER.debug("Could not take away a link's token", exc_info=True)


# The page scripts and the frontend glue (the "lovelace" alias panel, silent
# subscriptions) live in mirror_core.py. Everything that decides what a visitor
# may reach stays here and runs before that glue sees a message.


class MirrorSession:
    """One visitor's websocket, proxied through a read-only viewer connection."""

    def __init__(
        self,
        hass: HomeAssistant,
        ws: web.WebSocketResponse,
        user: User,
        token: RefreshToken,
        remote: str | None,
        *,
        public_path: str,
        dashboard: str,
        access: Access,
        publish: Callable[[dict[str, Any]], dict[str, Any]],
        title: str | None = None,
        notes: Any = None,
        core: Any,
        panels: list[Panel] | None = None,
        access_now: Callable[[], Access] | None = None,
    ) -> None:
        from homeassistant.components.websocket_api.connection import ActiveConnection
        from homeassistant.components.websocket_api.messages import (
            error_message,
        )

        self._hass = hass
        self._ws = ws
        self._public_path = public_path
        self._dashboard = dashboard
        # What may be read is asked for each time, not kept from the moment
        # the visitor connected: a dashboard the owner has edited since counts
        # as it is now.
        self._access_now = access_now or (lambda: access)
        self._publish = publish
        self._title = title
        # Everything the link shows, the main dashboard first.
        self._site = list(panels or [Panel(path=public_path, dashboard=dashboard, title=title)])
        # lovelace/config requests in flight: which dashboard each asked for.
        self._asked: dict[int, str] = {}
        # Where the owner's diagnostics are kept (the coordinator).
        self._notes = notes
        self._note = getattr(notes, "note_refusal", None) or (lambda _what: None)
        # The kind of every request passed on to Home Assistant, by its id.
        # An answer goes through the filter of the request it answers; an id
        # is used once (see handle), so that never changes afterwards.
        self._types: dict[int, str] = {}
        self._last_id = 0
        # Requests passed on and not answered yet.
        self._awaiting: set[int] = set()
        # Subscriptions that are about one entity (a forecast, a calendar),
        # and which: its events stop when the entity is no longer published.
        self._subjects: dict[int, str] = {}
        # render_template subscriptions whose results are checked before
        # they are passed on, with their text for the owner's diagnostics.
        self._watched: dict[int, str] = {}
        # The aircraft and ships this visitor was sent, the latest last.
        self._niner_sent: dict[tuple[str, str], dict[str, Any]] = {}
        # subscribe_condition subscriptions that are open.
        self._conditions: set[int] = set()
        # The frontend glue, called only after this class's own filters.
        self._core = core.Session(public_path=public_path, dashboard=dashboard)
        from .data import template_reader

        self._read_template = template_reader(hass)
        self._loop = hass.loop
        self._error = error_message
        self._connection = ActiveConnection(
            _LOGGER, hass, self._send, user, token, remote
        )

    @property
    def _access(self) -> Access:
        return self._access_now()

    @property
    def _entities(self) -> set[str]:
        return self._access.entities

    @property
    def _statistics(self) -> set[str]:
        return self._access.statistics

    # -- outbound (Home Assistant -> visitor) ---------------------------------

    def _send(self, message: bytes | str | dict[str, Any]) -> None:
        if isinstance(message, (bytes, str)):
            raw = message.decode() if isinstance(message, bytes) else message
            try:
                message = json.loads(raw)
            except ValueError:
                return  # nothing Home Assistant sends; nothing to check it by
        if not isinstance(message, dict):
            return
        message = self._filter_outbound(message)
        if message is not None:
            # Filters first, glue second: the glue only adapts what may be seen.
            message = self._core.outbound(self._types.get(message.get("id"), ""), message)
            self._loop.create_task(self._ws.send_str(json.dumps(message, default=str)))

    def _filter_outbound(self, message: dict[str, Any]) -> dict[str, Any] | None:
        msg_id = message.get("id")
        kind = self._types.get(msg_id) if isinstance(msg_id, int) else None
        if kind is None:
            # Not the answer to anything passed on from here, so there is no
            # telling what it holds or which filter it needs: it stays here.
            _LOGGER.debug("Mirror: dropped a message for no known request (%s)", message.get("type"))
            return None
        if message.get("type") == "result":
            self._awaiting.discard(msg_id)
        elif message.get("type") == "pong" and kind == "ping":
            self._awaiting.discard(msg_id)
            return message
        elif message.get("type") != "event" or kind not in EVENT_SOURCES:
            # An event under the id of a request that has no events.
            _LOGGER.debug("Mirror: dropped a %s for %s", message.get("type"), kind)
            return None
        if message.get("type") == "result" and message.get("success") is False:
            # Diagnostics: an error Home Assistant itself returned to a forwarded
            # message. These surface in the page as unhandled rejections.
            _LOGGER.debug("Mirror: HA answered %s with %s", kind, message.get("error"))
            self._conditions.discard(msg_id)
            if self._watched.pop(msg_id, None) is not None:
                # An error can quote what the template read on its way to
                # failing, so an assembled template's is not passed on.
                return self._error(msg_id, "template_error", TEMPLATE_NOT_RENDERED)
            return message
        if msg_id in self._watched and message.get("type") == "event":
            return self._watched_template_event(msg_id, message)
        if kind in FRONTEND_DATA_TYPES:
            # Results for get_*, events for subscribe_*: both carry the data.
            pin_default_panel(message.get("result"), self._public_path)
            pin_default_panel(message.get("event"), self._public_path)
            return message
        if message.get("type") == "result" and kind in FRIGATE_ANSWER_TYPES:
            # Frigate answers in JSON text, so this comes before the checks
            # on lists and dicts below.
            message["result"] = self._access.frigate_answer(kind, message.get("result"))
        elif message.get("type") == "result" and isinstance(message.get("result"), (list, dict)):
            result = message["result"]
            if kind == "get_states":
                message["result"] = [
                    s for s in result if self._entity_allowed(s.get("entity_id"))
                ]
            elif kind in ("config/entity_registry/list",):
                message["result"] = [
                    e for e in result if self._entity_allowed(e.get("entity_id"))
                ]
            elif kind == "config/entity_registry/list_for_display" and isinstance(result, dict):
                result["entities"] = [
                    e for e in result.get("entities", []) if self._entity_allowed(e.get("ei"))
                ]
            elif kind == "entity/source" and isinstance(result, dict):
                message["result"] = {
                    k: v for k, v in result.items() if self._entity_allowed(k)
                }
            elif kind == "config/entity_registry/get_entries" and isinstance(result, dict):
                message["result"] = {
                    k: v for k, v in result.items() if self._entity_allowed(k)
                }
            elif kind == "config/device_registry/list" and isinstance(result, list):
                message["result"] = public_devices(result, self._access.devices)
            elif kind == "get_config" and isinstance(result, dict):
                message["result"] = public_core_config(
                    result, self._title, self._access.hide_location
                )
            elif kind == EARTH_CARD and isinstance(result, dict):
                message["result"] = self._access.earth_answer(result)
            elif kind == "uix/get_foundries" and isinstance(result, dict):
                message["result"] = self._access.uix_payload(result)
            elif kind in STATISTIC_LIST_TYPES and isinstance(result, list):
                message["result"] = [
                    s for s in result
                    if isinstance(s, dict) and s.get("statistic_id") in self._statistics
                ]
            elif kind == "logbook/get_events" and isinstance(result, list):
                message["result"] = self._logbook_entries(result)
            elif kind == "history/history_during_period" and isinstance(result, dict):
                # Asked for published entities only; checked again on the way
                # back, against what is published now.
                message["result"] = {k: v for k, v in result.items() if self._entity_allowed(k)}
            elif kind == "lovelace/resources" and isinstance(result, list):
                wanted = getattr(self._notes, "addon_wanted", None)
                if wanted is not None:
                    message["result"] = [
                        r for r in result if not isinstance(r, dict) or wanted(r.get("url"))
                    ]
            elif kind == "get_panels" and isinstance(result, dict):
                message["result"] = self._panels(result)
            elif kind == "lovelace/config" and isinstance(result, dict):
                message["result"] = self._published(result, self._asked.pop(message.get("id"), None))
            elif kind == "auth/current_user" and isinstance(result, dict):
                result["is_admin"] = False
                result["is_owner"] = False
        elif message.get("type") == "event" and kind == "subscribe_entities":
            event = message.get("event") or {}
            for bucket in ("a", "c", "r"):
                if isinstance(event.get(bucket), dict):
                    event[bucket] = {
                        k: v for k, v in event[bucket].items() if self._entity_allowed(k)
                    }
                elif isinstance(event.get(bucket), list):
                    event[bucket] = [k for k in event[bucket] if self._entity_allowed(k)]
        elif message.get("type") == "event" and kind == "subscribe_events":
            event = message.get("event") or {}
            data = event.get("data") or {}
            if "entity_id" in data and not self._entity_allowed(data.get("entity_id")):
                return None
            if event.get("event_type") == "lovelace_updated":
                # Only the published dashboard exists for the visitor, under
                # its public name; edits to any other are nobody's business.
                changed = next(
                    (p for p in self._panels_of_site()
                     if p.kind == "dashboard" and p.dashboard == data.get("url_path")),
                    None,
                )
                if changed is None:
                    return None
                event["data"] = {**data, "url_path": changed.path}
            elif event.get("event_type") == "core_config_updated":
                # The frontend reads the (filtered) configuration again; the
                # changed values themselves, location included, are not sent.
                event["data"] = {}
        elif message.get("type") == "event" and kind == "uix/connect":
            message["event"] = self._access.uix_payload(message.get("event"))
        elif message.get("type") == "event" and kind in FRIGATE_PUSH_TYPES:
            checked = self._access.frigate_event(message.get("event"))
            if checked is None:
                return None
            message["event"] = checked
        elif message.get("type") == "event" and kind in NINER_CARDS:
            checked = self._access.niner_event(kind, message.get("event"))
            if checked is None:
                self._end_subscription(msg_id)
                return None
            message["event"] = checked
            self._niner_sent.update(niner_items(checked))
            while len(self._niner_sent) > MAX_NINER_SENT:
                del self._niner_sent[next(iter(self._niner_sent))]
        elif message.get("type") == "event" and kind == "logbook/event_stream":
            event = message.get("event")
            if isinstance(event, dict) and isinstance(event.get("events"), list):
                event["events"] = self._logbook_entries(event["events"])
        elif message.get("type") == "event" and kind == "history/stream":
            # A stream runs on after it was asked for. Each piece is held to
            # what is published when it is sent: an entity that has since
            # left a list that picks its own entities is left out from then.
            event = message.get("event")
            if isinstance(event, dict) and isinstance(event.get("states"), dict):
                event["states"] = {k: v for k, v in event["states"].items() if self._entity_allowed(k)}
        elif message.get("type") == "event" and msg_id in self._subjects:
            if not self._entity_allowed(self._subjects[msg_id]):
                self._subjects.pop(msg_id, None)
                self._end_subscription(msg_id)
                return None
        return message

    def _watched_template_event(self, msg_id: int, message: dict[str, Any]) -> dict[str, Any]:
        """A result of a template that was not written in a published view.

        Home Assistant says with every result which entities the template
        read. If all of them are published the result goes to the visitor.
        If not, the result is withheld, the subscription is ended, and the
        page is told the template failed."""
        event = message.get("event")
        if not isinstance(event, dict) or "result" not in event:
            # An error or a warning from rendering it. Such a text can quote
            # what the template read, so the visitor gets a fixed one.
            return {
                "id": msg_id,
                "type": "event",
                "event": {"error": TEMPLATE_NOT_RENDERED, "level": "ERROR"},
            }
        listeners = event.get("listeners")
        if self._access.template_reads_allowed(listeners):
            # Home Assistant hands these over as sets; a list is what the page
            # gets from Home Assistant itself.
            event["listeners"] = {
                key: sorted(value) if isinstance(value, (set, frozenset)) else value
                for key, value in listeners.items()
            }
            return message
        read = listeners if isinstance(listeners, dict) else {}
        outside = sorted(
            e for e in read.get("entities") or [] if not self._entity_allowed(e)
        )
        if read.get("all"):
            why = "it goes through every entity"
        elif read.get("domains"):
            why = "it goes through every entity of " + ", ".join(sorted(read["domains"]))
        elif outside:
            why = "it reads " + ", ".join(outside[:8]) + ", not on a published view"
        else:
            why = "Home Assistant did not say what it read"
        self._note(f"Template not rendered for a visitor: {why}. Template: {self._watched[msg_id][:300]}")
        _LOGGER.debug("Mirror withheld a template result (%s)", why)
        self._end_subscription(msg_id)
        return {
            "id": msg_id,
            "type": "event",
            "event": {"error": TEMPLATE_NOT_RENDERED, "level": "ERROR"},
        }

    def _unpublished_entities_in(self, variables: Any) -> list[str]:
        """Entities named in a template's variables that exist and are not
        published. A string that only looks like an entity id is no concern."""
        found: set[str] = set()
        stack, seen = [variables], 0
        while stack and seen < 5000:
            seen += 1
            value = stack.pop()
            if isinstance(value, str):
                if (
                    "." in value
                    and len(value) < 256
                    and not self._entity_allowed(value)
                    and self._hass.states.get(value) is not None
                ):
                    found.add(value)
            elif isinstance(value, dict):
                stack.extend(value.values())
            elif isinstance(value, list):
                stack.extend(value)
        return sorted(found)

    def _forget_if_ended(self, subscription: Any) -> None:
        """After a visitor cancelled a subscription: stop keeping its watch,
        but only once Home Assistant really has none under that id. Cancelled
        before it has started, it starts afterwards all the same, and its
        results must still be checked."""
        if (
            isinstance(subscription, int)
            and subscription not in self._awaiting
            and subscription not in self._connection.subscriptions
        ):
            self._watched.pop(subscription, None)
            self._conditions.discard(subscription)
            self._subjects.pop(subscription, None)

    def _end_subscription(self, msg_id: int) -> None:
        """Stop a forwarded subscription from this side."""
        self._watched.pop(msg_id, None)
        unsubscribe = self._connection.subscriptions.pop(msg_id, None)
        if unsubscribe is not None:
            try:
                unsubscribe()
            except Exception:  # noqa: BLE001 - ending it must not end the visit
                _LOGGER.debug("Could not end subscription %s", msg_id, exc_info=True)

    def _niner_lookup(self, kind: str, msg: dict[str, Any]) -> dict[str, str] | None:
        """What a Channel Niner photograph or route is looked up by, or None.

        Every lookup makes this home ask a public service. So it has to be
        about something this visitor was sent, with what was sent about it
        rather than what the visitor's page says, and all visitors together
        get only so many."""
        if self._access.niner_problem(NINER_LOOKUPS[kind]):
            return None
        wanted = niner_lookup(kind, msg, self._niner_sent)
        if wanted is None:
            return None
        now = time.monotonic()
        while _LOOKUPS and now - _LOOKUPS[0] > NINER_LOOKUP_SECONDS:
            _LOOKUPS.popleft()
        if len(_LOOKUPS) >= MAX_NINER_LOOKUPS:
            return None
        _LOOKUPS.append(now)
        return wanted

    def _entity_allowed(self, entity_id: Any) -> bool:
        if self._entities is None:
            return True
        return isinstance(entity_id, str) and entity_id in self._entities

    def _logbook_entries(self, entries: list[Any]) -> list[dict[str, Any]]:
        """Logbook lines of entities that are published now, each without
        who or what caused it."""
        return [
            self._logbook_entry(entry)
            for entry in entries
            if isinstance(entry, dict)
            and ("entity_id" not in entry or self._entity_allowed(entry.get("entity_id")))
        ]

    @staticmethod
    def _logbook_entry(entry: dict[str, Any]) -> dict[str, Any]:
        """A logbook line without who or what caused it: the owner's users
        and automations are not the visitor's business."""
        return {k: v for k, v in entry.items() if not k.startswith("context_")}

    def _panels_of_site(self) -> list[Panel]:
        site = getattr(self, "_site", None)
        return site or [Panel(path=self._public_path, dashboard=self._dashboard, title=self._title)]

    def _panels(self, panels: dict[str, Any]) -> dict[str, Any]:
        """The panels that exist for the visitor: what the link publishes,
        each under its public address, and nothing else of the owner's
        sidebar. The frontend asks for lovelace/config with a public address,
        which is turned back into the real dashboard's."""
        out: dict[str, Any] = {}
        # Every entry is written here in full. What the viewer was told about
        # the owner's panel is only a fallback for name and icon: the owner
        # may keep a panel out of their own sidebar or for administrators
        # only, and then the viewer is told it is hidden, or nothing at all.
        shown = {"require_admin": False, "config_panel_domain": None,
                 "show_in_sidebar": True, "default_visible": True}
        for item in self._panels_of_site():
            source = (panels.get(item.dashboard) or {}) if item.dashboard else {}
            icon = getattr(item, "icon", None) or source.get("icon")
            if item.kind == "energy":
                out[item.path] = {
                    "component_name": "energy",
                    "icon": icon or "mdi:lightning-bolt",
                    "title": item.title or source.get("title") or "energy",
                    "config": source.get("config"),
                    "url_path": item.path,
                    **shown,
                }
            elif item.kind == "frigate":
                out[item.path] = {
                    "component_name": "iframe",
                    "icon": "mdi:cctv",
                    "title": item.title or "Frigate",
                    "config": {"url": f"/{item.path}/ui/"},
                    "url_path": item.path,
                    **shown,
                }
            else:
                out[item.path] = {
                    "component_name": "lovelace",
                    "icon": icon,
                    "title": item.title or source.get("title") or "Dashboard",
                    "config": {"mode": "storage"},
                    "url_path": item.path,
                    **shown,
                }
        return out

    def _published(self, config: dict[str, Any], dashboard: str | None = None) -> dict[str, Any]:
        """Publish exactly the chosen views; the others are not even sent to the
        browser (sanitize.publish_config).

        If the configured views are gone (renamed, deleted), publish nothing
        rather than the first view: that one was never chosen and may be private."""
        if dashboard is None or dashboard == self._dashboard:
            return self._publish(config)
        return self._publish(config, dashboard)

    # -- inbound (visitor -> Home Assistant) ----------------------------------

    def _reply_ok(self, msg_id: int, result: Any = None) -> None:
        self._loop.create_task(
            self._ws.send_str(
                json.dumps({"id": msg_id, "type": "result", "success": True, "result": result})
            )
        )

    def _refuse(self, msg_id: Any, kind: Any, why: str = "") -> None:
        count = getattr(self._notes, "note_refused_type", None)
        if count is not None:
            count(f"{str(kind)[:80]} {why}".strip())
        self._loop.create_task(
            self._ws.send_str(
                json.dumps(self._error(msg_id or 0, "unauthorized", "Read-only public view"))
            )
        )
        _LOGGER.debug("Mirror refused %s %s", kind, why)

    def handle(self, msg: dict[str, Any]) -> None:
        kind = msg.get("type")
        msg_id = msg.get("id")
        if isinstance(msg_id, bool):
            msg_id = None
        if isinstance(msg_id, int):
            # Before anything is noted down about the message: an id is used
            # once and ids only go up, as Home Assistant itself demands. A
            # second message under an id already used would otherwise put its
            # own kind in place of the first one's, and the first one's
            # answers and events would go through the wrong filter, or none.
            if msg_id <= self._last_id:
                self._loop.create_task(
                    self._ws.send_str(
                        json.dumps(self._error(msg_id, "id_reuse", "Identifier values have to increase."))
                    )
                )
                return
            self._last_id = msg_id

        # Requests that must not be forwarded but where "nothing" is the honest
        # answer for a viewer: no notifications, no repair issues, and the
        # frontend's own error reports are simply dropped. Answering these with
        # an error instead leaves unhandled rejections in the frontend.
        if isinstance(msg_id, int) and (
            kind in QUIET_TYPES
            or (kind == "call_service" and msg.get("domain") == "system_log")
        ):
            result = QUIET_TYPES.get(kind)
            if isinstance(kind, str) and (
                kind.endswith(("/subscribe", "/connect")) or kind.startswith("subscribe_")
            ):
                # Remembered, so that cancelling it later is answered here too
                # instead of reaching Home Assistant, which never heard of it.
                self._core.silent_subscription(msg_id)
            self._loop.create_task(
                self._ws.send_str(
                    json.dumps({"id": msg_id, "type": "result", "success": True, "result": result})
                )
            )
            return

        if kind in PAGE_REPORT_TYPES:
            # The page telling the owner what went wrong in it (a card that
            # threw, a script that did not load). Kept for the owner's
            # diagnostics; it goes nowhere else and asks nothing of Home
            # Assistant.
            report = getattr(self._notes, "note_page_error", None)
            if report is not None and isinstance(msg.get("text"), str):
                report(f"{str(msg.get('view'))[:80]} [{str(msg.get('kind'))[:20]}] {msg['text'][:700]}")
            if isinstance(msg_id, int):
                self._reply_ok(msg_id)
            return

        if not isinstance(msg_id, int) or kind not in ALLOWED_TYPES:
            self._refuse(
                msg_id,
                kind,
                f"{msg.get('domain')}.{msg.get('service')}" if kind == "call_service" else "",
            )
            return

        answered, result = self._core.local_answer(kind, msg)
        if answered:
            self._reply_ok(msg_id, result)
            return

        if kind == "lovelace/dashboards/list":
            # Never forwarded: the owner's other dashboards do not exist here.
            self._reply_ok(msg_id, [
                {
                    "id": item.path,
                    "url_path": item.path,
                    "title": item.title or "Dashboard",
                    "mode": "storage",
                    "show_in_sidebar": len(self._panels_of_site()) > 1,
                    "require_admin": False,
                }
                for item in self._panels_of_site() if item.kind == "dashboard"
            ])
            return
        if kind == "subscribe_events":
            if msg.get("event_type", "*") not in ALLOWED_EVENT_TYPES:
                # Never forwarded. How the frontend is told (an error, or a
                # subscription that never fires) is the glue's business.
                self._reply_ok(msg_id, self._core.silent_subscription(msg_id))
                return
        elif kind == "subscribe_entities" and self._entities is not None:
            msg = {**msg, "entity_ids": sorted(self._entities)}
        elif kind in ("history/history_during_period", "history/stream"):
            wanted = msg.get("entity_ids") or []
            msg = {**msg, "entity_ids": [e for e in wanted if self._entity_allowed(e)]}
            if not msg["entity_ids"]:
                self._loop.create_task(self._ws.send_str(json.dumps({"id": msg_id, "type": "result", "success": True, "result": {}})))
                return
        elif kind in LOGBOOK_TYPES:
            # By entity only, and only published ones; a search by device or
            # across everything would list the whole house.
            wanted = msg.get("entity_ids") or []
            allowed = [e for e in wanted if self._entity_allowed(e)]
            if not allowed:
                if kind == "logbook/get_events":
                    self._reply_ok(msg_id, [])
                else:
                    self._reply_ok(msg_id, self._core.silent_subscription(msg_id))
                return
            msg = {k: v for k, v in msg.items() if k not in ("device_ids", "context_id")}
            msg["entity_ids"] = allowed
        elif kind == "recorder/statistics_during_period" and self._statistics is not None:
            wanted = msg.get("statistic_ids") or []
            msg = {**msg, "statistic_ids": [s for s in wanted if s in self._statistics]}
            if not msg["statistic_ids"]:
                # Nothing published was asked for: nothing is the answer.
                self._reply_ok(msg_id, {})
                return
        elif kind == "recorder/statistic_during_period":
            if msg.get("statistic_id") not in self._statistics:
                self._refuse(msg_id, kind, "(statistic not on a published view)")
                return
        elif kind == "recorder/get_statistics_metadata":
            wanted = msg.get("statistic_ids") or sorted(self._statistics)
            msg = {**msg, "statistic_ids": [s for s in wanted if s in self._statistics]}
        elif kind in ("weather/subscribe_forecast", "calendar/event/subscribe"):
            if not self._entity_allowed(msg.get("entity_id")):
                self._refuse(msg_id, kind, "(entity not on a published view)")
                return
            self._subjects[msg_id] = msg["entity_id"]
        elif kind in NINER_CARDS:
            why = self._access.niner_problem(kind)
            if why:
                self._note(f"Channel Niner map not shown to a visitor: {why}.")
                self._refuse(msg_id, kind, f"({why})")
                return
        elif kind == EARTH_CARD:
            asked = self._access.earth_request(msg)
            if asked is None:
                self._refuse(msg_id, kind, "(no such card on a published view)")
                return
            msg = {"id": msg_id, "type": kind, **asked}
        elif kind in NINER_LOOKUPS:
            lookup = self._niner_lookup(kind, msg)
            if lookup is None:
                self._refuse(msg_id, kind, "(nothing this visitor was shown, or too many lookups)")
                return
            msg = {"id": msg_id, "type": kind, **lookup}
        elif kind == "config/entity_registry/get":
            if not self._entity_allowed(msg.get("entity_id")):
                self._refuse(msg_id, kind, "(entity not on a published view)")
                return
        elif kind == "entity/source":
            wanted = msg.get("entity_ids") or sorted(self._entities)
            msg = {**msg, "entity_ids": [e for e in wanted if self._entity_allowed(e)]}
        elif kind == "config/entity_registry/get_entries":
            wanted = msg.get("entity_ids") or []
            msg = {**msg, "entity_ids": [e for e in wanted if self._entity_allowed(e)]}
        elif kind in CAMERA_TYPES:
            entity_id = msg.get("entity_id")
            if not (isinstance(entity_id, str) and entity_id.startswith("camera.")
                    and self._entity_allowed(entity_id)):
                self._refuse(msg_id, kind, "(camera not on a published view)")
                return
            if not self._access.camera_streams:
                if kind == "camera/capabilities":
                    # Still pictures only: the frontend then asks for no stream.
                    self._reply_ok(msg_id, {"frontend_stream_types": []})
                    return
                if kind in CAMERA_STREAM_TYPES:
                    self._refuse(msg_id, kind, "(live streams are switched off)")
                    return
            if kind == "camera/webrtc/offer":
                # A visitor watches and listens; nothing of theirs is sent to
                # the camera, whatever the page offered.
                offer = listen_only_sdp(msg.get("offer"))
                if offer is None:
                    self._refuse(msg_id, kind, "(not an offer)")
                    return
                msg = {**msg, "offer": offer}
        elif kind == "auth/sign_path":
            path = local_path(msg.get("path"))
            msg = {**msg, "path": path}
            if self._access.stream_info_allowed(path):
                # A stream's description names the camera's address at home,
                # so the page is pointed at the public endpoint, which serves
                # a cleaned copy, rather than given a link to the original.
                self._reply_ok(msg_id, {"path": f"/{self._public_path}{path}"})
                return
            if self._access.stream_socket_allowed(path):
                # A live stream's socket is go2rtc's own, which would also
                # take a microphone. The page is pointed at the public
                # endpoint, which opens it and passes on requests to watch.
                self._reply_ok(msg_id, {"path": f"/{self._public_path}{path}"})
                return
            if not self._access.path_allowed(path):
                self._note(f"Link not signed for a visitor (not published): {str(path)[:200]}")
                self._refuse(msg_id, kind, "(path not published)")
                return
            expires = msg.get("expires")
            if isinstance(expires, int) and expires > MAX_SIGN_SECONDS:
                msg = {**msg, "expires": MAX_SIGN_SECONDS}
        elif kind == "media_source/resolve_media":
            if not self._access.media_allowed(msg.get("media_content_id")):
                self._refuse(msg_id, kind, "(media not on a published view)")
                return
        elif kind.startswith("frigate/"):
            checked = self._access.frigate_request(kind, msg)
            if checked is None:
                self._note(
                    f"Frigate request not passed on for a visitor (camera not published): {kind}"
                    f" {msg.get('camera') or msg.get('cameras') or ''}"
                )
                self._refuse(msg_id, kind, "(Frigate camera not published)")
                return
            msg = checked
        elif kind in ("frontend/get_system_data", "frontend/subscribe_system_data"):
            # Read once or subscribed to, the same keys and no others.
            key = msg.get("key")
            if key not in SYSTEM_DATA_KEYS or (key == "energy" and not self._access.energy):
                if kind == "frontend/get_system_data":
                    self._refuse(msg_id, kind, "(not a visitor's)")
                else:
                    # As Home Assistant answers for a key nobody has set, and
                    # then nothing more.
                    count = getattr(self._notes, "note_refused_type", None)
                    if count is not None:
                        count(f"{kind} (not a visitor's)")
                    self._core.silent_subscription(msg_id)
                    self._loop.create_task(
                        self._ws.send_str(json.dumps({"id": msg_id, "type": "event", "event": {"value": None}}))
                    )
                    self._reply_ok(msg_id)
                return
        elif kind.startswith("energy/"):
            # The energy settings name the house's meters, tariffs and solar
            # arrays. They are a visitor's only if the link shows energy.
            if not self._access.energy:
                if kind == "energy/get_prefs":
                    # Home Assistant's own answer where none are set.
                    self._loop.create_task(
                        self._ws.send_str(json.dumps(self._error(msg_id, "not_found", "No prefs")))
                    )
                else:
                    self._refuse(msg_id, kind, "(energy is not published)")
                return
            if kind == "energy/fossil_energy_consumption":
                asked = [msg.get("co2_statistic_id"), *(msg.get("energy_statistic_ids") or [])]
                if not all(isinstance(s, str) and s in self._statistics for s in asked):
                    self._refuse(msg_id, kind, "(statistic not published)")
                    return
        elif kind == "lovelace/config":
            # Asked for by public address. Any other name, "lovelace" and no
            # name at all get the link's main dashboard: whatever is asked,
            # a dashboard that is not published is never read.
            wanted = next(
                (p for p in self._panels_of_site()
                 if p.kind == "dashboard" and p.path == msg.get("url_path")),
                None,
            )
            real = wanted.dashboard if wanted else self._dashboard
            self._asked[msg_id] = real
            msg = {**msg, "url_path": real}
        elif kind == "subscribe_condition":
            condition = msg.get("condition")
            # A state compared with another entity's ("state: input_select.x")
            # reads that entity as well.
            outside = self._unpublished_entities_in(condition)
            if outside or not self._access.condition_allowed(condition):
                self._note(
                    "Condition not evaluated for a visitor: "
                    + (
                        "it names " + ", ".join(outside[:8]) + ", not on a published view."
                        if outside
                        else "it is neither a plain comparison of published entities"
                        " nor written in a published view."
                    )
                    + f" Condition: {json.dumps(condition, default=str)[:300]}"
                )
                self._refuse(msg_id, kind, "(not from a published view)")
                return
            if len(self._conditions) >= MAX_CONDITIONS:
                self._refuse(msg_id, kind, "(too many at once)")
                return
            self._conditions.add(msg_id)
        elif kind == "render_template":
            outside = self._unpublished_entities_in(msg.get("variables"))
            if outside:
                # A template the owner wrote for one entity ("{{ states(entity)
                # }}") must not be pointed at another by the visitor.
                self._note(
                    "Template not rendered for a visitor: its variables name "
                    + ", ".join(outside[:8]) + ", not on a published view."
                )
                self._refuse(msg_id, kind, "(variables name unpublished entities)")
                return
            trust, why = self._access.template_verdict(
                msg.get("template"), msg.get("variables"), getattr(self, "_read_template", None)
            )
            if trust is None:
                self._note(
                    f"Template not rendered for a visitor: {why}."
                    f" Template: {str(msg.get('template'))[:300]}"
                )
                self._refuse(msg_id, kind, "(not from a published view)")
                return
            if trust == "checked":
                # Read before it runs (policy.assembled_template_problem),
                # rendered under watch (see _watched_template_event), with a
                # limit on how long it may take, and without Home Assistant's
                # own error texts, which can quote what a template read.
                given = msg.get("timeout")
                limit = (
                    min(given, CHECKED_TEMPLATE_SECONDS)
                    if isinstance(given, (int, float)) and not isinstance(given, bool) and given > 0
                    else CHECKED_TEMPLATE_SECONDS
                )
                msg = {**msg, "timeout": limit, "report_errors": False, "strict": False}
                self._watched[msg_id] = msg["template"][:300]

        self._types[msg_id] = kind
        self._awaiting.add(msg_id)
        self._connection.async_handle(self._core.inbound(kind, msg))
        if kind == "unsubscribe_events":
            self._forget_if_ended(msg.get("subscription"))

    def close(self) -> None:
        self._connection.async_handle_close()


async def async_serve_websocket(
    hass: HomeAssistant,
    request: web.Request,
    *,
    public_path: str,
    dashboard: str,
    access: Access,
    publish: Callable[[dict[str, Any]], dict[str, Any]],
    title: str | None = None,
    notes: Any = None,
    panels: list[Panel] | None = None,
    access_now: Callable[[], Access] | None = None,
    link: str | None = None,
) -> web.WebSocketResponse:
    """The public websocket endpoint."""
    global _connections  # noqa: PLW0603

    ws = web.WebSocketResponse(heartbeat=55)
    await ws.prepare(request)

    if _connections >= MAX_CONNECTIONS:
        await ws.send_str(json.dumps({"type": "auth_invalid", "message": "Too many viewers"}))
        await ws.close()
        return ws

    from homeassistant.const import __version__

    await ws.send_str(json.dumps({"type": "auth_required", "ha_version": __version__}))
    first = await ws.receive()
    if first.type != WSMsgType.TEXT or json.loads(first.data).get("type") != "auth":
        await ws.close()
        return ws
    await ws.send_str(json.dumps({"type": "auth_ok", "ha_version": __version__}))

    from . import assets

    core = assets.mirror_core()
    if core is None:
        await ws.send_str(json.dumps({"type": "auth_invalid", "message": "Mirror mode is not available"}))
        await ws.close()
        return ws

    user, token = await async_get_viewer(hass, link)
    session = MirrorSession(
        hass, ws, user, token, request.remote,
        public_path=public_path, dashboard=dashboard, access=access,
        publish=publish, title=title, notes=notes, core=core, panels=panels,
        access_now=access_now,
    )
    _connections += 1
    # The link's own list of open sockets: revoking it hangs up on them.
    sockets = getattr(notes, "sockets", None)
    if sockets is not None:
        sockets.add(ws)
    try:
        async for message in ws:
            if message.type != WSMsgType.TEXT:
                break
            try:
                data = json.loads(message.data)
            except ValueError:
                continue
            items = data if isinstance(data, list) else [data]
            for item in items:
                if isinstance(item, dict):
                    session.handle(item)
    finally:
        _connections -= 1
        if sockets is not None:
            sockets.discard(ws)
        session.close()
    return ws


async def async_render_page(
    hass: HomeAssistant,
    public_path: str,
    loading_background: str | None = None,
    show_header: bool = False,
    paths: list[str] | None = None,
    app: tuple[str, str] | None = None,
    addon_wanted: Callable[[Any], bool] | None = None,
    starting: bool = False,
) -> str | None:
    """Home Assistant's own index page, with the page scripts put in place."""
    from homeassistant.components import frontend

    from . import assets

    core = assets.mirror_core()
    if core is None:
        return None

    view = None
    for resource in hass.http.app.router.resources():
        if isinstance(resource, frontend.IndexView):
            view = resource
            break
    if view is None:
        raise RuntimeError("frontend index is not available")

    template = view._template_cache or await hass.async_add_executor_job(view.get_template)  # noqa: SLF001
    html = template.render(
        theme_color=frontend.MANIFEST_JSON["theme_color"],
        extra_modules=[
            url for url in hass.data[frontend.DATA_EXTRA_MODULE_URL].urls
            if addon_wanted is None or addon_wanted(url)
        ],
        extra_js_es5=hass.data[frontend.DATA_EXTRA_JS_URL_ES5].urls,
    )
    return core.assemble_page(
        html, public_path, loading_background, show_header, paths, app, assets.icon_version(public_path),
        starting=starting,
    )
