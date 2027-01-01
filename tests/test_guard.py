"""Proxy detection and the public session caps."""

from __future__ import annotations

import pytest

pytest.importorskip("homeassistant")

from aiohttp.test_utils import make_mocked_request  # noqa: E402

from custom_components.public_access.guard import (  # noqa: E402
    SessionLimiter,
    proxy_not_trusted,
)


def _request(remote, xff=None):
    headers = {"X-Forwarded-For": xff} if xff else {}
    request = make_mocked_request("GET", "/public_solar", headers=headers)
    return request.clone(remote=remote)


def test_direct_visit_is_fine():
    assert proxy_not_trusted(_request("192.168.1.10")) is None


def test_trusted_proxy_rewrites_remote_to_the_visitor():
    assert proxy_not_trusted(_request("203.0.113.7", "203.0.113.7")) is None


def test_untrusted_proxy_is_reported():
    assert proxy_not_trusted(_request("172.69.9.16", "203.0.113.7")) == "172.69.9.16"


def test_per_client_cap():
    limiter = SessionLimiter(total=10, per_client=2)
    assert limiter.acquire("a") and limiter.acquire("a")
    assert not limiter.acquire("a")
    assert limiter.acquire("b")
    limiter.release("a")
    assert limiter.acquire("a")


def test_total_cap_and_release():
    limiter = SessionLimiter(total=2, per_client=5)
    assert limiter.acquire("a") and limiter.acquire("b")
    assert not limiter.acquire("c")
    limiter.release("b")
    assert limiter.acquire("c")
    for client in ("a", "c"):
        limiter.release(client)
    assert limiter.active == 0


def test_cloudflare_address_as_visitor_is_reported():
    """Cloudflare, then NPM, with only NPM trusted: HA settles on Cloudflare."""
    assert proxy_not_trusted(_request("172.69.9.16", "203.0.113.7, 172.69.9.16")) == "172.69.9.16"


def test_the_visitor_address_first_in_the_chain_is_fine():
    assert proxy_not_trusted(_request("203.0.113.7", "203.0.113.7, 172.69.9.16")) is None


def _cf_request(remote, xff=None, cf_ip=None):
    headers = {}
    if xff:
        headers["X-Forwarded-For"] = xff
    if cf_ip:
        headers["CF-Connecting-IP"] = cf_ip
    return make_mocked_request("GET", "/public_solar", headers=headers).clone(remote=remote)


def test_visitor_behind_cloudflare_with_no_proxy_settings():
    from custom_components.public_access.guard import visitor_address

    request = _cf_request("172.69.9.16", "203.0.113.7, 172.69.9.16", "203.0.113.7")
    assert visitor_address(request) == "203.0.113.7"


def test_visitor_behind_cloudflare_then_untrusted_npm():
    from custom_components.public_access.guard import visitor_address

    request = _cf_request("172.30.33.2", "203.0.113.7, 172.69.9.16", "203.0.113.7")
    assert visitor_address(request) == "203.0.113.7"


def test_forged_cf_header_is_ignored_from_a_non_cloudflare_address():
    from custom_components.public_access.guard import visitor_address

    assert visitor_address(_cf_request("198.51.100.9", cf_ip="1.2.3.4")) == "198.51.100.9"


def test_local_proxy_without_cloudflare_uses_its_last_hop():
    from custom_components.public_access.guard import visitor_address

    assert visitor_address(_cf_request("192.168.1.5", "203.0.113.7")) == "203.0.113.7"


def test_trusted_setup_keeps_home_assistants_answer():
    from custom_components.public_access.guard import visitor_address

    assert visitor_address(_cf_request("203.0.113.7", "203.0.113.7, 172.69.9.16", "203.0.113.7")) == "203.0.113.7"


KEY = "k" * 32


def _front_request(key=None, visitor=None, remote="2a06:98c0:3600::103"):
    headers = {"CF-Connecting-IP": "2a06:98c0:3600::103"}
    if key is not None:
        headers["X-Public-Access-Key"] = key
    if visitor is not None:
        headers["X-Public-Access-Visitor"] = visitor
    return make_mocked_request("GET", "/public_solar", headers=headers).clone(remote=remote)


def test_own_front_with_the_key_names_the_visitor():
    from custom_components.public_access.guard import visitor_address, visitor_source

    for remote in ("2a06:98c0:3600::103", "127.0.0.1", "198.51.100.9"):
        request = _front_request(KEY, "203.0.113.7", remote)
        assert visitor_address(request, KEY) == "203.0.113.7"
        assert visitor_source(request, KEY) == "own_front"
    assert visitor_address(_front_request(KEY, "2001:db8::1"), KEY) == "2001:db8::1"


@pytest.mark.parametrize(
    ("sent", "visitor", "stored"),
    [
        (None, "203.0.113.7", KEY),  # no key
        ("wrong" * 8, "203.0.113.7", KEY),
        ("\u00e9" * 32, "203.0.113.7", KEY),
        ("", "203.0.113.7", ""),  # none set: an empty key opens nothing
        ("", "203.0.113.7", None),
        ("short", "203.0.113.7", "short"),
        (KEY, "not an address", KEY),
        (KEY, None, KEY),
    ],
)
def test_a_named_visitor_is_not_believed_otherwise(sent, visitor, stored):
    from custom_components.public_access.guard import visitor_address, visitor_source

    request = _front_request(sent, visitor)
    assert visitor_address(request, stored) == "2a06:98c0:3600::103"
    assert visitor_source(request, stored) == "cloudflare"


def test_visitors_behind_one_front_have_a_cap_each():
    from custom_components.public_access.guard import visitor_address

    limiter = SessionLimiter(total=65, per_client=4)
    for n in range(1, 11):
        for _ in range(4):
            assert limiter.acquire(visitor_address(_front_request(KEY, f"203.0.113.{n}"), KEY))
    assert not limiter.acquire(visitor_address(_front_request(KEY, "203.0.113.1"), KEY))


def test_a_visitor_is_told_why_there_is_no_room():
    limiter = SessionLimiter(total=3, per_client=2)
    assert limiter.full("a") == limiter.full(None) == ""
    limiter.acquire("a")
    limiter.acquire("a")
    assert limiter.full("a") == "address" and limiter.full("b") == ""
    limiter.acquire("b")
    assert limiter.full("a") == "address" and limiter.full("b") == limiter.full("c") == "page"
    assert limiter.active == 3, "asking takes no place"
    limiter.release("a")
    assert limiter.full("a") == limiter.full("c") == ""
