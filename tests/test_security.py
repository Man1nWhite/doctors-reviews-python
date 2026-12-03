import httpx
import pytest

from app.cache import AsyncTTLCache
from app.limiter import FixedWindowRateLimiter
from app.security import validate_public_dns, validate_url_shape
from collectors.base import InvalidURLError, Platform


@pytest.mark.asyncio
async def test_cache_expiration_key_isolation_and_eviction():
    now = [0.0]
    cache = AsyncTTLCache(5, 2, clock=lambda: now[0])
    await cache.set("sberzdorovie:https://docdoc.ru/doctor/a:page", {"mode": "page"})
    await cache.set("sberzdorovie:https://docdoc.ru/doctor/a:all", {"mode": "all"})
    assert await cache.get("sberzdorovie:https://docdoc.ru/doctor/a:page") == {"mode": "page"}
    assert await cache.get("sberzdorovie:https://docdoc.ru/doctor/a:all") == {"mode": "all"}
    await cache.set("prodoctorov:https://prodoctorov.ru/doctor/a:page", {"mode": "other"})
    assert await cache.get("sberzdorovie:https://docdoc.ru/doctor/a:page") is None
    now[0] = 6
    assert await cache.get("sberzdorovie:https://docdoc.ru/doctor/a:all") is None


@pytest.mark.asyncio
async def test_rate_limiter_returns_retry_after():
    limiter = FixedWindowRateLimiter(1, 60)
    assert (await limiter.check("ip:key"))[0]
    allowed, retry = await limiter.check("ip:key")
    assert not allowed
    assert retry > 0


@pytest.mark.asyncio
async def test_rate_limiter_prunes_stale_and_excess_buckets():
    now = [0.0]
    limiter = FixedWindowRateLimiter(2, 10, max_buckets=3, clock=lambda: now[0])
    for idx in range(3):
        assert (await limiter.check(f"ip:{idx}"))[0]
    for idx in range(3, 5):
        assert not (await limiter.check(f"ip:{idx}"))[0]
    assert len(limiter._buckets) == 3
    now[0] = 15.0
    assert (await limiter.check("ip:fresh"))[0]
    assert set(limiter._buckets.keys()) == {"ip:fresh"}


def test_url_rejects_userinfo_and_ports():
    with pytest.raises(InvalidURLError):
        validate_url_shape("https://user:pass@docdoc.ru/doctor/a", Platform.SBERZDOROVIE)
    with pytest.raises(InvalidURLError):
        validate_url_shape("https://docdoc.ru:8443/doctor/a", Platform.SBERZDOROVIE)


@pytest.mark.asyncio
@pytest.mark.parametrize("ip", ["127.0.0.1", "::1", "192.168.1.2", "169.254.1.1", "224.0.0.1", "0.0.0.0"])
async def test_dns_rejects_non_public_addresses(ip):
    async def resolver(host, port):
        return [(0, 0, 0, "", (ip, port))]

    with pytest.raises(InvalidURLError):
        await validate_public_dns("https://docdoc.ru/doctor/a", resolver)


@pytest.mark.asyncio
async def test_dns_accepts_public_ipv4_and_ipv6():
    async def resolver(host, port):
        return [(0, 0, 0, "", ("93.184.216.34", port)), (0, 0, 0, "", ("2606:2800:220:1:248:1893:25c8:1946", port, 0, 0))]

    await validate_public_dns("https://docdoc.ru/doctor/a", resolver)


@pytest.mark.asyncio
async def test_api_key_auth(monkeypatch):
    import main

    main.API_AUTH_ENABLED = True
    main.API_KEY = "test-key"
    main.app.state.rate_limiter = FixedWindowRateLimiter(100, 60)
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.get("/api/v1/getReviews")).status_code == 401
        assert (await client.get("/api/v1/getReviews", headers={"X-API-Key": "test-key"})).status_code == 400
    main.API_AUTH_ENABLED = False


def test_url_length_and_invalid_port_are_rejected():
    for url in ("https://docdoc.ru/" + "a" * 3000, "https://docdoc.ru:bad/"):
        with pytest.raises(InvalidURLError):
            validate_url_shape(url, Platform.SBERZDOROVIE)


@pytest.mark.asyncio
async def test_limiter_retains_recently_used_bucket():
    limiter = FixedWindowRateLimiter(1, 60, max_buckets=2)
    await limiter.check("active")
    await limiter.check("idle")
    assert not (await limiter.check("active"))[0]
    assert not (await limiter.check("new"))[0]
    assert not (await limiter.check("active"))[0]
    assert "idle" in limiter._buckets


@pytest.mark.asyncio
async def test_unauthenticated_rate_limit_cannot_be_reset_by_changing_api_key(monkeypatch):
    import main
    monkeypatch.setattr(main, "API_AUTH_ENABLED", False)
    main.app.state.rate_limiter = FixedWindowRateLimiter(1, 60)
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.get("/metrics", headers={"X-API-Key": "one"})).status_code == 200
        assert (await client.get("/metrics", headers={"X-API-Key": "two"})).status_code == 429


@pytest.mark.asyncio
async def test_non_ascii_api_key_header_is_rejected_without_crashing(monkeypatch):
    import main
    monkeypatch.setattr(main, "API_AUTH_ENABLED", True)
    monkeypatch.setattr(main, "API_KEY", "secret")
    main.app.state.rate_limiter = FixedWindowRateLimiter(100, 60)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test") as client:
        response = await client.get("/metrics", headers=[(b"x-api-key", b"\xff")])
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_missing_index_returns_controlled_error(monkeypatch, tmp_path):
    import main
    monkeypatch.setattr(main, "INDEX_FILE", tmp_path / "missing.html")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test") as client:
        response = await client.get("/")
    assert response.status_code == 500 and response.json() == {"error": "index_missing"}
