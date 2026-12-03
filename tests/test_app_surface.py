import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest

import main
from app.cache import AsyncTTLCache
from app.limiter import FixedWindowRateLimiter


@pytest.fixture(autouse=True)
def app_state(monkeypatch):
    monkeypatch.setattr(main, "STARTUP_WARMUP", False)
    monkeypatch.setattr(main, "API_AUTH_ENABLED", False)
    monkeypatch.setattr(main, "API_KEY", "")
    original_index = getattr(main.app.state, "index_html", None)
    main.app.state.cache = AsyncTTLCache(60, 10)
    main.app.state.blocked_cache = AsyncTTLCache(60, 10)
    main.app.state.collections = {}
    main.app.state.semaphore = asyncio.Semaphore(1)
    main.app.state.rate_limiter = FixedWindowRateLimiter(100, 60)
    main.app.state.index_html = "<html>cached</html>"
    yield
    main.app.state.index_html = original_index


@pytest.fixture
def api_client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test")


@pytest.mark.asyncio
async def test_index_is_served_from_the_startup_cache(api_client):
    async with api_client as client:
        response = await client.get("/")

    assert response.status_code == 200
    assert response.text == "<html>cached</html>"


@pytest.mark.asyncio
async def test_index_is_not_read_from_disk_per_request(api_client, tmp_path, monkeypatch):
    # A different index.html in the working directory must not leak into the response.
    (tmp_path / "index.html").write_text("<html>from disk</html>", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    async with api_client as client:
        response = await client.get("/")

    assert response.text == "<html>cached</html>"


@pytest.mark.asyncio
async def test_missing_index_page_is_an_explicit_error(api_client):
    main.app.state.index_html = None

    async with api_client as client:
        response = await client.get("/")

    assert response.status_code == 500
    assert response.json() == {"error": "index_missing"}


@pytest.mark.asyncio
async def test_lifespan_preloads_the_index_page(monkeypatch):
    monkeypatch.setattr(main, "close_browser", AsyncMock())
    monkeypatch.setattr(main, "close_sentiment_client", AsyncMock())

    async with main.lifespan(main.app):
        assert main.app.state.index_html is not None
        assert "<html" in main.app.state.index_html

    # Naming the env var in the help text is fine; unrendered placeholders / secret values are not.
    assert "{{" not in main.app.state.index_html
    assert "sk-" not in main.app.state.index_html


def test_shipped_index_html_has_no_template_placeholders():
    content = main._load_index_html()

    assert content is not None
    assert "{{" not in content
    assert "sk-" not in content


@pytest.mark.asyncio
async def test_metrics_define_fallbacks_once(api_client):
    assert "fallbacks" not in main.metrics

    async with api_client as client:
        response = await client.get("/metrics")

    body = response.json()
    assert response.status_code == 200
    assert "fallbacks" in body
    assert "browser_launches" in body
    assert "requests" in body


def test_server_options_make_proxy_trust_explicit(monkeypatch):
    monkeypatch.delenv("TRUSTED_PROXY_IPS", raising=False)
    options = main.server_options()

    assert options["proxy_headers"] is True
    assert options["forwarded_allow_ips"] == "127.0.0.1"
    assert options["host"] == "0.0.0.0" and options["port"] == 9000

    monkeypatch.setenv("TRUSTED_PROXY_IPS", "10.0.0.5,10.0.0.6")
    assert main.server_options()["forwarded_allow_ips"] == "10.0.0.5,10.0.0.6"

    # An empty value means "trust nobody", so X-Forwarded-For from clients is ignored.
    monkeypatch.setenv("TRUSTED_PROXY_IPS", "")
    assert main.server_options()["forwarded_allow_ips"] == ""


@pytest.mark.asyncio
async def test_forwarded_for_header_cannot_bypass_the_app_rate_limit(api_client):
    main.app.state.rate_limiter = FixedWindowRateLimiter(1, 60)

    async with api_client as client:
        first = await client.post(
            "/api/v1/checkSentiment", content=b"{}", headers={"X-Forwarded-For": "203.0.113.1"}
        )
        second = await client.post(
            "/api/v1/checkSentiment", content=b"{}", headers={"X-Forwarded-For": "203.0.113.2"}
        )

    assert first.status_code == 400
    assert second.status_code == 429
    assert second.json() == {"error": "rate_limited"}
