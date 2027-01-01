"""Protections in front of the public page: who the visitor is, and session caps."""

from __future__ import annotations

from collections import Counter
import hmac
from ipaddress import ip_address, ip_network

from aiohttp import web
from aiohttp.hdrs import X_FORWARDED_FOR

CF_CONNECTING_IP = "CF-Connecting-IP"
# What the owner's own front (a Cloudflare Worker) sends along: the link's key,
# and the address of the visitor it is asking for.
FRONT_KEY_HEADER = "X-Public-Access-Key"
FRONT_VISITOR_HEADER = "X-Public-Access-Visitor"
# A key shorter than this is taken for none.
FRONT_KEY_MIN = 24


def front_visitor(request: web.Request, key: str | None) -> str | None:
    """The visitor named by the owner's own front, if it proves to be that.

    A Cloudflare Worker that fetches this page from another domain arrives from
    one fixed address, whoever it asks for, and Cloudflare lets it say no more
    in CF-Connecting-IP. All visitors would then share one visitor's limits. So
    the Worker names the visitor in a header of its own, believed only together
    with the link's key: anyone else could otherwise claim a fresh address with
    every request and escape the limits.
    """
    if not key or len(key) < FRONT_KEY_MIN:
        return None
    given = request.headers.get(FRONT_KEY_HEADER, "")
    if not hmac.compare_digest(given.encode("utf-8", "replace"), key.encode()):
        return None
    try:
        return str(ip_address(request.headers.get(FRONT_VISITOR_HEADER, "").strip()))
    except ValueError:
        return None


def proxy_not_trusted(request: web.Request) -> str | None:
    """Return the proxy's address when Home Assistant does not trust it.

    Behind Cloudflare or a reverse proxy the visitor's address travels in
    X-Forwarded-For. When `http: use_x_forwarded_for` and `trusted_proxies` are
    set, Home Assistant replaces `request.remote` with an address from that
    header; when they are not, `request.remote` stays the proxy's. Home
    Assistant then bans the proxy itself after a few failed logins, and every
    visitor behind it gets 403.
    """
    header = request.headers.get(X_FORWARDED_FOR)
    if not header or not request.remote:
        return None
    forwarded = [part.strip() for part in header.split(",") if part.strip()]
    if request.remote not in forwarded:
        return request.remote
    # Two proxies in a row (Cloudflare, then NPM) with only the inner one
    # trusted: Home Assistant settles on Cloudflare's address, which is in the
    # header, so the check above passes although visitors still share it.
    if _is_cloudflare(request.remote):
        return request.remote
    return None


# https://www.cloudflare.com/ips/ — the proxy most owners put in front.
_CLOUDFLARE = [
    ip_network(net)
    for net in (
        "173.245.48.0/20", "103.21.244.0/22", "103.22.200.0/22", "103.31.4.0/22",
        "141.101.64.0/18", "108.162.192.0/18", "190.93.240.0/20", "188.114.96.0/20",
        "197.234.240.0/22", "198.41.128.0/17", "162.158.0.0/15", "104.16.0.0/13",
        "104.24.0.0/14", "172.64.0.0/13", "131.0.72.0/22", "2400:cb00::/32",
        "2606:4700::/32", "2803:f800::/32", "2405:b500::/32", "2405:8100::/32",
        "2a06:98c0::/29", "2c0f:f248::/32",
    )
]


def _is_cloudflare(address: str) -> bool:
    try:
        ip = ip_address(address)
    except ValueError:
        return False
    return any(ip in net for net in _CLOUDFLARE)


class SessionLimiter:
    """Caps concurrent public websocket sessions, overall and per address.

    Each session holds a subscription on Home Assistant, so the cap is what
    stops a crowd (or one visitor with a hundred tabs) from loading it.
    """

    def __init__(self, total: int, per_client: int) -> None:
        self._total = total
        self._per_client = per_client
        self._clients: Counter[str] = Counter()

    @property
    def active(self) -> int:
        return sum(self._clients.values())

    def full(self, client: str | None) -> str:
        """Why this visitor would be turned away now: "address" when it is
        their own address that has as many pages open as it may, "page" when
        everybody's places are taken, and "" when there is room."""
        if self._clients.get(client or "unknown", 0) >= self._per_client:
            return "address"
        return "page" if self.active >= self._total else ""

    def acquire(self, client: str | None) -> bool:
        key = client or "unknown"
        if self.full(client):
            return False
        self._clients[key] += 1
        return True

    def release(self, client: str | None) -> None:
        key = client or "unknown"
        self._clients[key] -= 1
        if self._clients[key] <= 0:
            del self._clients[key]


def visitor_address(request: web.Request, front_key: str | None = None) -> str | None:
    """The visitor's own address, with no proxy settings needed in Home Assistant.

    Caps and rate limits must count visitors, not the proxy they share. Home
    Assistant only resolves the real address when every proxy in front of it is
    listed in its trusted proxies, which few owners set up. So:

    * a request with the link's key comes from the owner's own front, which
      names the visitor (``front_visitor``);
    * a connection from Cloudflare carries the visitor in CF-Connecting-IP,
      which Cloudflare sets itself and a visitor cannot forge through it;
    * a connection from the owner's own network is their reverse proxy (NPM):
      the last X-Forwarded-For entry is the address it saw, and when that is
      Cloudflare, CF-Connecting-IP again names the visitor.
    """
    if (named := front_visitor(request, front_key)) is not None:
        return named
    remote = request.remote
    if remote is None:
        return None
    if _is_cloudflare(remote):
        return request.headers.get(CF_CONNECTING_IP, remote).strip()
    if _is_private(remote):
        header = request.headers.get(X_FORWARDED_FOR, "")
        hops = [part.strip() for part in header.split(",") if part.strip()]
        if hops:
            last = hops[-1]
            if _is_cloudflare(last):
                return request.headers.get(CF_CONNECTING_IP, last).strip()
            return last
    return remote


def _is_private(address: str) -> bool:
    try:
        ip = ip_address(address)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback


def visitor_source(request: web.Request, front_key: str | None = None) -> str:
    """Which rule of visitor_address applied, for diagnostics."""
    if front_visitor(request, front_key) is not None:
        return "own_front"
    remote = request.remote or ""
    if _is_cloudflare(remote):
        return "cloudflare"
    if _is_private(remote) and request.headers.get(X_FORWARDED_FOR):
        return "local_proxy"
    return "direct"
