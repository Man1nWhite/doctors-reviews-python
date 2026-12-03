from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable
from urllib.parse import urlparse

from collectors.base import InvalidURLError, Platform, SOURCE_CONFIGS

Resolver = Callable[[str, int], Awaitable[list[tuple]]]


def _default_resolver(host: str, port: int) -> Awaitable[list[tuple]]:
    return asyncio.get_running_loop().run_in_executor(None, socket.getaddrinfo, host, port, socket.AF_UNSPEC, socket.SOCK_STREAM)


def validate_url_shape(url: str, platform: Platform) -> str:
    if not isinstance(url, str) or len(url) > 2048:
        raise InvalidURLError("URL is missing or too long")
    try:
        parsed = urlparse(url.strip())
        port = parsed.port
    except ValueError as exc:
        raise InvalidURLError("Invalid URL") from exc
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None or parsed.password is not None:
        raise InvalidURLError("URL is not allowed")
    if port not in (None, 80, 443):
        raise InvalidURLError("URL port is not allowed")
    host = parsed.hostname.rstrip(".").lower()
    config = SOURCE_CONFIGS[platform]
    if not any(host == domain or host.endswith("." + domain) for domain in config.domains):
        raise InvalidURLError("URL domain is not allowed")
    return parsed._replace(fragment="").geturl()


async def resolve_public_addresses(host: str, port: int, resolver: Resolver = _default_resolver) -> list[str]:
    """Resolve once and reject the whole answer if any address is not public."""
    try:
        addresses = await resolver(host, port)
    except (OSError, socket.gaierror) as exc:
        raise InvalidURLError("URL DNS lookup failed") from exc
    ips = list(dict.fromkeys(item[4][0] for item in addresses if len(item) > 4 and item[4]))
    try:
        for ip in ips:
            if "%" in ip:
                raise InvalidURLError("URL DNS lookup returned a scoped address")
            address = ipaddress.ip_address(ip)
            if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
                address = address.ipv4_mapped
            if (not address.is_global or address.is_private or address.is_loopback or address.is_link_local
                    or address.is_multicast or address.is_reserved or address.is_unspecified):
                raise InvalidURLError("URL resolves to a non-public address")
    except ValueError as exc:
        raise InvalidURLError("URL DNS lookup returned an invalid address") from exc
    if not ips:
        raise InvalidURLError("URL resolves to a non-public address")
    return ips


async def validate_public_dns(url: str, resolver: Resolver = _default_resolver) -> None:
    parsed = urlparse(url)
    if not parsed.hostname:
        raise InvalidURLError("URL host is missing")
    await resolve_public_addresses(parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80), resolver)
