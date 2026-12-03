import httpx
import pytest

from app import security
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
    for idx in range(5):
        assert (await limiter.check(f"ip:{idx}"))[0]
    assert len(limiter._buckets) <= 3
    now[0] = 15.0
    assert (await limiter.check("ip:fresh"))[0]
    assert set(limiter._buckets.keys()) == {"ip:fresh"}


@pytest.mark.asyncio
async def test_rate_limiter_keeps_a_blocked_bucket_when_other_keys_flood_in():
    now = [0.0]
    limiter = FixedWindowRateLimiter(1, 60, max_buckets=2, clock=lambda: now[0])

    assert (await limiter.check("hot"))[0]
    assert (await limiter.check("flood-1"))[0]
    # The victim is now blocked; under FIFO its bucket was the oldest and fell out next.
    assert not (await limiter.check("hot"))[0]
    assert (await limiter.check("flood-2"))[0]
    allowed, _ = await limiter.check("hot")
    assert not allowed, "an active rate-limited bucket must not be evicted by key flooding"
    assert len(limiter._buckets) <= 2


def test_url_rejects_overlong_values():
    with pytest.raises(InvalidURLError):
        validate_url_shape("https://docdoc.ru/" + "a" * 3000, Platform.SBERZDOROVIE)
    base = "https://docdoc.ru/"
    assert len(validate_url_shape(base + "a" * (2048 - len(base)), Platform.SBERZDOROVIE)) == 2048
    with pytest.raises(InvalidURLError):
        validate_url_shape(base + "a" * (2049 - len(base)), Platform.SBERZDOROVIE)
    assert validate_url_shape(base + "a" * 1000, Platform.SBERZDOROVIE).startswith(base)
    with pytest.raises(InvalidURLError):
        validate_url_shape(None, Platform.SBERZDOROVIE)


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


@pytest.fixture(autouse=True)
def clean_dns_cache():
    security.clear_dns_cache()
    yield
    security.clear_dns_cache()


@pytest.mark.asyncio
async def test_dns_validation_is_cached_per_host_and_port():
    calls = []

    async def resolver(host, port):
        calls.append((host, port))
        return [(0, 0, 0, "", ("93.184.216.34", port))]

    for index in range(20):
        await security.validate_public_dns_cached(f"https://docdoc.ru/doctor/{index}", resolver)

    assert len(calls) == 1
    await security.validate_public_dns_cached("https://docdoc.ru:443/doctor/a", resolver)
    assert len(calls) == 1, "the explicit :443 and the default https port share an entry"
    await security.validate_public_dns_cached("http://docdoc.ru/doctor/a", resolver)
    assert calls[-1] == ("docdoc.ru", 80)


@pytest.mark.asyncio
async def test_dns_cache_is_not_shared_between_resolvers():
    async def first(host, port):
        return [(0, 0, 0, "", ("93.184.216.34", port))]

    async def second(host, port):
        return [(0, 0, 0, "", ("10.0.0.1", port))]

    await security.validate_public_dns_cached("https://docdoc.ru/doctor/a", first)
    with pytest.raises(InvalidURLError):
        await security.validate_public_dns_cached("https://docdoc.ru/doctor/a", second)


@pytest.mark.asyncio
async def test_dns_failures_are_not_cached(monkeypatch):
    calls = []

    async def failing(host, port):
        calls.append(host)
        raise OSError("resolver down")

    with pytest.raises(InvalidURLError):
        await security.validate_public_dns_cached("https://docdoc.ru/doctor/a", failing)
    with pytest.raises(InvalidURLError):
        await security.validate_public_dns_cached("https://docdoc.ru/doctor/a", failing)

    assert len(calls) == 2, "a transient resolver error must not be cached for the whole TTL"


@pytest.mark.asyncio
async def test_dns_cache_expires(monkeypatch):
    calls = []

    async def resolver(host, port):
        calls.append(host)
        return [(0, 0, 0, "", ("93.184.216.34", port))]

    monkeypatch.setattr(security, "DNS_CACHE_TTL", 0)
    await security.validate_public_dns_cached("https://docdoc.ru/doctor/a", resolver)
    await security.validate_public_dns_cached("https://docdoc.ru/doctor/a", resolver)

    assert len(calls) == 2


@pytest.mark.asyncio
async def test_dns_cache_is_bounded():
    async def resolver(host, port):
        return [(0, 0, 0, "", ("93.184.216.34", port))]

    for index in range(security.DNS_CACHE_MAX_ENTRIES + 20):
        await security.validate_public_dns_cached(f"https://docdoc.ru/doctor/{index}", resolver)

    assert len(security._dns_cache) <= security.DNS_CACHE_MAX_ENTRIES


@pytest.mark.asyncio
async def test_browser_and_http_client_use_the_cached_validator():
    import inspect

    from collectors.browser import CamoufoxClient
    from collectors.http_client import HTTPClient

    assert inspect.signature(CamoufoxClient.__init__).parameters["url_validator"].default is security.validate_public_dns_cached
    assert inspect.signature(HTTPClient.__init__).parameters["url_validator"].default is security.validate_public_dns_cached
