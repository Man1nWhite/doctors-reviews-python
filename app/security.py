from __future__ import annotations

import asyncio
import ipaddress
import os
import socket
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from urllib.parse import urlparse

from collectors.base import InvalidURLError, Platform, normalize_url

Resolver = Callable[[str, int], Awaitable[list[tuple]]]


def _default_resolver(host: str, port: int) -> Awaitable[list[tuple]]:
    return asyncio.get_running_loop().run_in_executor(None, socket.getaddrinfo, host, port, socket.AF_UNSPEC, socket.SOCK_STREAM)


def validate_url_shape(url: str, platform: Platform) -> str:
    """Kept as the public entry point; rules live in collectors.base.normalize_url."""
    return normalize_url(url, platform)


async def validate_public_dns(url: str, resolver: Resolver = _default_resolver) -> None:
    host = urlparse(url).hostname
    if not host:
        raise InvalidURLError("URL host is missing")
    try:
        addresses = await resolver(host, urlparse(url).port or (443 if urlparse(url).scheme == "https" else 80))
    except (OSError, socket.gaierror) as exc:
        raise InvalidURLError("URL DNS lookup failed") from exc
    ips = {item[4][0] for item in addresses if len(item) > 4 and item[4]}
    if not ips or any(not ipaddress.ip_address(ip).is_global or ipaddress.ip_address(ip).is_private or ipaddress.ip_address(ip).is_loopback or ipaddress.ip_address(ip).is_link_local or ipaddress.ip_address(ip).is_multicast or ipaddress.ip_address(ip).is_reserved or ipaddress.ip_address(ip).is_unspecified for ip in ips):
        raise InvalidURLError("URL resolves to a non-public address")


# --- DNS validation cache -------------------------------------------------------------------
# The browser guard validates every subresource, and a single page issues dozens of requests to
# the same few hosts. Without a cache each one costs a getaddrinfo round trip in the threadpool.
DNS_CACHE_TTL = float(os.getenv("DNS_CACHE_TTL_SECONDS", "60"))
DNS_CACHE_MAX_ENTRIES = int(os.getenv("DNS_CACHE_MAX_ENTRIES", "1024"))

_dns_cache: OrderedDict[tuple[str, int, object], float] = OrderedDict()
_dns_lock = asyncio.Lock()


def clear_dns_cache() -> None:
    _dns_cache.clear()


def _dns_key(url: str, resolver: Resolver) -> tuple[str, int, object] | None:
    parsed = urlparse(url)
    if not parsed.hostname:
        return None
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    # The resolver is part of the key so tests (and any injected resolver) never share entries
    # with the production resolver.
    return (parsed.hostname, port, resolver)


async def validate_public_dns_cached(url: str, resolver: Resolver = _default_resolver) -> None:
    """Same check as validate_public_dns, but successes are cached per (host, port, resolver).

    Only successful lookups are cached: caching a failure would turn a transient resolver
    problem into a DNS outage for the whole TTL.
    """
    key = _dns_key(url, resolver)
    if key is not None:
        async with _dns_lock:
            expires_at = _dns_cache.get(key)
            if expires_at is not None and expires_at > time.monotonic():
                _dns_cache.move_to_end(key)
                return
    await validate_public_dns(url, resolver)
    if key is None:
        return
    async with _dns_lock:
        _dns_cache[key] = time.monotonic() + DNS_CACHE_TTL
        _dns_cache.move_to_end(key)
        while len(_dns_cache) > DNS_CACHE_MAX_ENTRIES:
            _dns_cache.popitem(last=False)
