import asyncio
from unittest.mock import AsyncMock

import httpcore
import pytest

from app.security import resolve_public_addresses
from collectors.base import InvalidURLError
from collectors.http_client import HTTPClient
from collectors.pinned_backend import PublicAddressBackend


@pytest.mark.asyncio
@pytest.mark.parametrize("ips", [[], ["127.0.0.1"], ["::1"], ["8.8.8.8", "192.168.1.1"], ["::ffff:127.0.0.1"], ["not-an-ip"]])
async def test_connection_resolver_rejects_nonpublic_and_mixed_dns(ips):
    async def resolve(host, port):
        return [(0, 0, 0, "", (ip, port)) for ip in ips]
    with pytest.raises(InvalidURLError):
        await resolve_public_addresses("docdoc.ru", 443, resolve)


@pytest.mark.asyncio
async def test_connect_uses_numeric_validated_ip_and_does_not_resolve_again():
    # The adversarial resolver would return a private address on its second call.
    resolver_calls = []
    async def resolver(host, port):
        resolver_calls.append((host, port))
        return ["8.8.8.8"] if len(resolver_calls) == 1 else ["127.0.0.1"]
    delegate = AsyncMock(spec=httpcore.AsyncNetworkBackend)
    stream = object()
    delegate.connect_tcp.return_value = stream
    backend = PublicAddressBackend(delegate, resolver)
    assert await backend.connect_tcp("docdoc.ru", 443, timeout=1) is stream
    assert resolver_calls == [("docdoc.ru", 443)]
    assert delegate.connect_tcp.await_args.args == ("8.8.8.8", 443)


@pytest.mark.asyncio
async def test_bad_dns_never_reaches_delegate():
    async def raw_resolver(host, port):
        return [(0, 0, 0, "", ("8.8.8.8", port)), (0, 0, 0, "", ("127.0.0.1", port))]
    async def resolver(host, port):
        return await resolve_public_addresses(host, port, raw_resolver)
    delegate = AsyncMock(spec=httpcore.AsyncNetworkBackend)
    with pytest.raises(InvalidURLError):
        await PublicAddressBackend(delegate, resolver).connect_tcp("docdoc.ru", 443, timeout=1)
    delegate.connect_tcp.assert_not_awaited()


@pytest.mark.asyncio
async def test_dns_timeout_is_a_connect_timeout():
    async def resolver(host, port):
        await asyncio.Event().wait()
    delegate = AsyncMock(spec=httpcore.AsyncNetworkBackend)
    with pytest.raises(httpcore.ConnectTimeout):
        await PublicAddressBackend(delegate, resolver).connect_tcp("docdoc.ru", 443, timeout=0.01)
    delegate.connect_tcp.assert_not_awaited()


@pytest.mark.asyncio
async def test_httpx_direct_path_keeps_hostname_for_host_and_tls():
    class Stream(httpcore.AsyncNetworkStream):
        def __init__(self):
            self.hostname = None
            self.writes = b""
            self.response = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nOK"
        async def start_tls(self, ssl_context, server_hostname=None, timeout=None):
            self.hostname = server_hostname
            assert ssl_context.check_hostname
            return self
        async def write(self, buffer, timeout=None):
            self.writes += buffer
        async def read(self, max_bytes, timeout=None):
            chunk, self.response = self.response[:max_bytes], self.response[max_bytes:]
            return chunk
        async def aclose(self):
            pass
        def get_extra_info(self, info):
            return None

    stream = Stream()
    delegate = AsyncMock(spec=httpcore.AsyncNetworkBackend)
    delegate.connect_tcp.return_value = stream
    async def resolver(host, port):
        assert (host, port) == ("docdoc.ru", 443)
        return ["8.8.8.8"]
    async with HTTPClient(("docdoc.ru",), proxy="", url_validator=AsyncMock()) as client:
        backend = client._client._transport._pool._network_backend
        assert isinstance(backend, PublicAddressBackend)
        backend.delegate, backend.resolver = delegate, resolver
        response = await client.get("https://docdoc.ru/doctor/a")
    assert response.text == "OK"
    assert delegate.connect_tcp.await_args.args == ("8.8.8.8", 443)
    assert stream.hostname == "docdoc.ru"
    assert b"host: docdoc.ru" in stream.writes.lower()


@pytest.mark.asyncio
async def test_connect_tries_only_validated_addresses_on_failure():
    delegate = AsyncMock(spec=httpcore.AsyncNetworkBackend)
    delegate.connect_tcp.side_effect = [httpcore.ConnectError("unreachable"), "connected"]
    async def resolver(host, port):
        return ["8.8.8.8", "1.1.1.1"]
    assert await PublicAddressBackend(delegate, resolver).connect_tcp("docdoc.ru", 443, timeout=1) == "connected"
    assert [call.args[0] for call in delegate.connect_tcp.await_args_list] == ["8.8.8.8", "1.1.1.1"]


@pytest.mark.asyncio
async def test_rebinding_between_preflight_and_connection_never_connects_to_private_listener():
    contacted = asyncio.Event()
    async def listener(reader, writer):
        contacted.set()
        writer.close()
        await writer.wait_closed()
    server = await asyncio.start_server(listener, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    count = 0
    async def raw_resolver(host, port):
        nonlocal count
        count += 1
        ip = "8.8.8.8" if count == 1 else "127.0.0.1"
        return [(0, 0, 0, "", (ip, port))]
    async def checked_resolver(host, port):
        return await resolve_public_addresses(host, port, raw_resolver)
    await checked_resolver("docdoc.ru", port)  # preflight is public
    async with HTTPClient(("docdoc.ru",), proxy="", url_validator=AsyncMock()) as client:
        backend = client._client._transport._pool._network_backend
        backend.resolver = checked_resolver
        with pytest.raises(InvalidURLError):
            await backend.connect_tcp("docdoc.ru", port, timeout=1)
    server.close()
    await server.wait_closed()
    assert not contacted.is_set()
    assert count == 2
