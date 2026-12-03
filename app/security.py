from __future__ import annotations

import asyncio
import ipaddress
import socket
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
