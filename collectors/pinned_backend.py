"""Connection-time DNS validation for direct httpcore connections only.

Not used by browsers or upstream proxies.  The original host remains in the
httpcore request, so HTTP Host and TLS SNI/certificate checks still use it.
"""
from __future__ import annotations

import asyncio

import httpcore

from app.security import resolve_public_addresses


class PublicAddressBackend(httpcore.AsyncNetworkBackend):
    def __init__(self, delegate: httpcore.AsyncNetworkBackend, resolver=resolve_public_addresses):
        self.delegate = delegate
        self.resolver = resolver

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        # The timeout covers DNS and all attempted addresses, not just each socket.
        try:
            async with asyncio.timeout(timeout):
                addresses = await self.resolver(host, port)
                last_error = None
                for address in addresses:
                    try:
                        return await self.delegate.connect_tcp(address, port, timeout=timeout,
                                                               local_address=local_address, socket_options=socket_options)
                    except httpcore.ConnectError as exc:
                        last_error = exc
                if last_error is not None:
                    raise last_error
                raise httpcore.ConnectError("No validated address")
        except TimeoutError as exc:
            raise httpcore.ConnectTimeout("DNS or connection timed out") from exc

    async def connect_unix_socket(self, path, timeout=None, socket_options=None):
        raise httpcore.ConnectError("Unix sockets are not allowed")

    async def sleep(self, seconds):
        await self.delegate.sleep(seconds)
