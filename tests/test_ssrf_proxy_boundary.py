"""Characterize the open remote-proxy DNS rebinding risk using local listeners.

This is intentionally xfailed until the actual proxy destination is enforced.
The fake proxy and sensitive service both run on loopback; no external network is used.
"""
import asyncio
from unittest.mock import AsyncMock

import pytest

from collectors.http_client import HTTPClient


class ProxyBoundaryNotEnforced(AssertionError):
    pass


@pytest.mark.asyncio
@pytest.mark.xfail(strict=True, raises=ProxyBoundaryNotEnforced, reason="The upstream proxy can independently resolve a validated hostname to a private address")
async def test_proxy_cannot_connect_to_private_address_after_public_preflight():
    contacted = asyncio.Event()

    async def sensitive(reader, writer):
        contacted.set()
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nOK")
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    sensitive_server = await asyncio.start_server(sensitive, "127.0.0.1", 0)
    sensitive_port = sensitive_server.sockets[0].getsockname()[1]
    proxy_tasks = set()

    async def proxy(reader, writer):
        task = asyncio.current_task()
        proxy_tasks.add(task)
        upstream_writer = None
        try:
            request = await reader.readuntil(b"\r\n\r\n")
            # Simulates a proxy whose separate DNS lookup resolves the allowed
            # hostname to the sensitive listener after the public preflight.
            upstream_reader, upstream_writer = await asyncio.open_connection("127.0.0.1", sensitive_port)
            upstream_writer.write(request)
            await upstream_writer.drain()
            writer.write(await upstream_reader.read())
            await writer.drain()
        finally:
            if upstream_writer is not None:
                upstream_writer.close()
                await upstream_writer.wait_closed()
            writer.close()
            await writer.wait_closed()
            proxy_tasks.discard(task)

    proxy_server = await asyncio.start_server(proxy, "127.0.0.1", 0)
    proxy_port = proxy_server.sockets[0].getsockname()[1]
    preflight = AsyncMock()  # Simulates a successful public DNS preflight.
    try:
        async with HTTPClient(("docdoc.ru",), proxy=f"http://127.0.0.1:{proxy_port}",
                              url_validator=preflight, retries=0) as client:
            await client.get("http://docdoc.ru/doctor/a")
        preflight.assert_awaited_once()
        if contacted.is_set():
            raise ProxyBoundaryNotEnforced("proxy connected to a private service after preflight")
    finally:
        proxy_server.close()
        sensitive_server.close()
        await proxy_server.wait_closed()
        await sensitive_server.wait_closed()
        if proxy_tasks:
            await asyncio.gather(*proxy_tasks, return_exceptions=True)
