from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from openai import APIStatusError, RateLimitError

from starlette.requests import Request

import main
import sentiment_service
from app.cache import AsyncTTLCache
from app.limiter import FixedWindowRateLimiter


@pytest.fixture(autouse=True)
def sentiment_config(monkeypatch):
    monkeypatch.setattr(main, "API_AUTH_ENABLED", False)
    monkeypatch.setattr(main, "API_KEY", "")
    monkeypatch.setattr(sentiment_service, "AI_API_KEY", "test-key")
    monkeypatch.setattr(sentiment_service, "AI_API_URL", "https://openrouter.ai/api/v1")
    monkeypatch.setattr(sentiment_service, "AI_MODEL", "qwen/qwen3-30b-a3b:free")
    main.app.state.cache = AsyncTTLCache(60, 10)
    main.app.state.blocked_cache = AsyncTTLCache(60, 10)
    main.app.state.rate_limiter = FixedWindowRateLimiter(100, 60)


@pytest.fixture
def api_client():
    transport = httpx.ASGITransport(app=main.app)
    return httpx.AsyncClient(transport=transport, base_url="http://test")


@pytest.mark.asyncio
async def test_sentiment_endpoint_returns_single_sentiment(monkeypatch, api_client):
    check = AsyncMock(return_value="positive")
    monkeypatch.setattr(main, "check_review_sentiment", check)

    async with api_client as client:
        response = await client.post("/api/v1/checkSentiment", json={"review": "Врач помог"})

    assert response.status_code == 200
    assert response.json() == {"sentiment": "positive"}
    check.assert_awaited_once_with("Врач помог")


@pytest.mark.asyncio
async def test_sentiment_endpoint_returns_batch_sentiments(monkeypatch, api_client):
    check = AsyncMock(return_value={"results": [
        {"id": "positive", "sentiment": "positive"},
        {"id": "negative", "sentiment": "negative"},
    ]})
    monkeypatch.setattr(main, "check_batch_reviews_sentiment", check)
    reviews = [
        {"id": "positive", "text": "Отличный врач"},
        {"id": "negative", "text": "Ужасный сервис"},
    ]

    async with api_client as client:
        response = await client.post("/api/v1/checkSentiment", json={"reviews": reviews})

    assert response.status_code == 200
    assert response.json()["results"] == [
        {"id": "positive", "sentiment": "positive"},
        {"id": "negative", "sentiment": "negative"},
    ]
    check.assert_awaited_once_with(reviews)


@pytest.mark.asyncio
async def test_sentiment_endpoint_rejects_invalid_json(api_client):
    async with api_client as client:
        response = await client.post(
            "/api/v1/checkSentiment",
            content="not-json",
            headers={"Content-Type": "application/json"},
        )

    assert response.status_code == 400
    assert response.json() == {"error": "invalid_json"}


@pytest.mark.parametrize("url, expected", [
    ("https://api.example.com/v1", "https://api.example.com/v1"),
    ("https://api.example.com/v1/", "https://api.example.com/v1"),
    ("https://api.example.com/v1/chat/completions", "https://api.example.com/v1"),
    (None, None),
])
def test_normalize_provider_api_url(url, expected):
    assert sentiment_service.normalize_base_url(url) == expected


@pytest.mark.asyncio
async def test_sentiment_service_uses_configured_model(monkeypatch):
    completion = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content='{"positive": "positive", "negative": "negative"}'))]
    )
    create = AsyncMock(return_value=completion)
    monkeypatch.setattr(sentiment_service, "AI_MODEL", "qwen/qwen3-30b-a3b:free")
    monkeypatch.setattr(sentiment_service.client.chat.completions, "create", create)
    reviews = [
        {"id": "positive", "text": "Врач помог"},
        {"id": "negative", "text": "Врач не помог"},
    ]

    result = await sentiment_service.check_batch_reviews_sentiment(reviews)

    assert result == {"results": [
        {"id": "positive", "sentiment": "positive"},
        {"id": "negative", "sentiment": "negative"},
    ]}
    assert create.call_args.kwargs["model"] == "qwen/qwen3-30b-a3b:free"
    assert create.call_args.kwargs["response_format"] == {"type": "json_object"}


@pytest.mark.asyncio
async def test_sentiment_service_escapes_quotes_and_newlines_in_prompt(monkeypatch):
    import json as _json

    completion = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content='{"r\\"1": "positive"}'))]
    )
    create = AsyncMock(return_value=completion)
    monkeypatch.setattr(sentiment_service.client.chat.completions, "create", create)
    tricky = 'Врач сказал "всё отлично"\\n\nи добавил {"inject": "negative"}'

    result = await sentiment_service.check_batch_reviews_sentiment([{"id": 'r"1', "text": tricky}])

    assert result == {"results": [{"id": 'r"1', "sentiment": "positive"}]}
    prompt = create.call_args.kwargs["messages"][1]["content"]
    serialized = prompt.split("Input Data:\n", 1)[1].split("\n\nOutput Format:", 1)[0]
    assert _json.loads(serialized) == [{"id": 'r"1', "text": tricky.replace("\n", " ")}]


@pytest.mark.asyncio
async def test_live_openrouter_model_classifies_sentiment(live):
    if not live:
        pytest.skip("Use pytest -live to call the configured AI provider")
    original_key = sentiment_service.AI_API_KEY
    original_url = sentiment_service.AI_API_URL
    original_model = sentiment_service.AI_MODEL
    if not original_key or not original_url or not original_model:
        pytest.skip("AI_API_KEY, AI_API_URL and AI_MODEL are required")

    result = await sentiment_service.check_batch_reviews_sentiment([
        {"id": "positive", "text": "Врач внимательно выслушал, помог, лечение дало отличный результат."},
        {"id": "negative", "text": "Врач грубил, не выслушал, лечение не помогло. Никому не рекомендую."},
    ])

    assert "results" in result, result
    sentiments = {item["id"]: item["sentiment"] for item in result["results"]}
    assert sentiments["positive"] == "positive", result
    assert sentiments["negative"] == "negative", result


@pytest.mark.asyncio
async def test_sentiment_service_raises_for_invalid_ai_json(monkeypatch):
    completion = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="not-json"))]
    )
    create = AsyncMock(return_value=completion)
    monkeypatch.setattr(sentiment_service.client.chat.completions, "create", create)

    with pytest.raises(sentiment_service.SentimentResponseError):
        await sentiment_service.check_batch_reviews_sentiment([{"id": "1", "text": "Отзыв"}])


@pytest.mark.asyncio
async def test_sentiment_service_rejects_non_object_ai_json(monkeypatch):
    completion = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content='["positive", "negative"]'))]
    )
    monkeypatch.setattr(sentiment_service.client.chat.completions, "create", AsyncMock(return_value=completion))

    with pytest.raises(sentiment_service.SentimentResponseError):
        await sentiment_service.check_batch_reviews_sentiment([{"id": "1", "text": "Отзыв"}])


@pytest.mark.asyncio
async def test_sentiment_service_rejects_empty_ai_content(monkeypatch):
    completion = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=None))])
    monkeypatch.setattr(sentiment_service.client.chat.completions, "create", AsyncMock(return_value=completion))

    with pytest.raises(sentiment_service.SentimentResponseError):
        await sentiment_service.check_batch_reviews_sentiment([{"id": "1", "text": "Отзыв"}])


@pytest.mark.asyncio
async def test_sentiment_service_rejects_missing_choices(monkeypatch):
    monkeypatch.setattr(
        sentiment_service.client.chat.completions, "create", AsyncMock(return_value=SimpleNamespace(choices=[]))
    )

    with pytest.raises(sentiment_service.SentimentResponseError):
        await sentiment_service.check_batch_reviews_sentiment([{"id": "1", "text": "Отзыв"}])


@pytest.mark.asyncio
async def test_sentiment_service_normalizes_unknown_labels(monkeypatch):
    completion = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content='{"1": "POSITIVE", "2": "sarcastic", "3": null}'))]
    )
    monkeypatch.setattr(sentiment_service.client.chat.completions, "create", AsyncMock(return_value=completion))

    result = await sentiment_service.check_batch_reviews_sentiment([
        {"id": "1", "text": "a"},
        {"id": "2", "text": "b"},
        {"id": "3", "text": "c"},
    ])

    assert [item["sentiment"] for item in result["results"]] == ["positive", "unknown", "unknown"]


@pytest.mark.asyncio
async def test_sentiment_service_requires_ai_configuration(monkeypatch):
    monkeypatch.setattr(sentiment_service, "AI_MODEL", "")

    with pytest.raises(sentiment_service.SentimentUnavailableError):
        await sentiment_service.check_batch_reviews_sentiment([{"id": "1", "text": "Отзыв"}])


@pytest.mark.asyncio
async def test_sentiment_service_maps_rate_limit_error(monkeypatch):
    request = httpx.Request("POST", "https://api.example.com/v1/chat/completions")
    error = RateLimitError("slow down", response=httpx.Response(429, request=request), body=None)
    monkeypatch.setattr(sentiment_service.client.chat.completions, "create", AsyncMock(side_effect=error))

    with pytest.raises(sentiment_service.SentimentRateLimitedError):
        await sentiment_service.check_batch_reviews_sentiment([{"id": "1", "text": "Отзыв"}])


@pytest.mark.asyncio
async def test_sentiment_service_maps_api_error(monkeypatch):
    request = httpx.Request("POST", "https://api.example.com/v1/chat/completions")
    error = APIStatusError("boom", response=httpx.Response(500, request=request), body=None)
    monkeypatch.setattr(sentiment_service.client.chat.completions, "create", AsyncMock(side_effect=error))

    with pytest.raises(sentiment_service.SentimentUpstreamError):
        await sentiment_service.check_batch_reviews_sentiment([{"id": "1", "text": "Отзыв"}])


@pytest.mark.asyncio
async def test_sentiment_client_close_is_idempotent(monkeypatch):
    closed = AsyncMock()
    monkeypatch.setattr(sentiment_service.client, "close", closed)

    await sentiment_service.close_sentiment_client()
    await sentiment_service.close_sentiment_client()

    assert closed.await_count == 2


@pytest.mark.asyncio
async def test_lifespan_closes_the_sentiment_client(monkeypatch):
    closed = AsyncMock()
    close_browser = AsyncMock()
    monkeypatch.setattr(main, "close_sentiment_client", closed)
    monkeypatch.setattr(main, "close_browser", close_browser)
    monkeypatch.setattr(main, "STARTUP_WARMUP", False)

    async with main.lifespan(main.app):
        pass

    closed.assert_awaited_once()
    close_browser.assert_awaited_once()


def make_request(body: bytes = b"", headers: dict[str, str] | None = None) -> Request:
    """Build a bare Request so tests can control Content-Length/chunking exactly."""
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/v1/checkSentiment",
        "headers": [(key.lower().encode(), value.encode()) for key, value in (headers or {}).items()],
        "query_string": b"",
    }

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    return Request(scope, receive)


def body_of(response) -> dict:
    import json as _json

    return _json.loads(response.body)


@pytest.mark.parametrize("content_length", ["abc", "-1", "1.5", ""])
@pytest.mark.asyncio
async def test_invalid_content_length_is_a_client_error(content_length):
    response = await main.sentiment_route(
        make_request(b'{"review": "x"}', {"content-length": content_length, "content-type": "application/json"})
    )

    assert response.status_code == 400
    assert body_of(response) == {"error": "invalid_content_length"}


@pytest.mark.asyncio
async def test_oversized_body_is_rejected_with_content_length(monkeypatch):
    monkeypatch.setattr(main, "SENTIMENT_MAX_BODY_BYTES", 16)
    response = await main.sentiment_route(
        make_request(b"x" * 100, {"content-length": "100", "content-type": "application/json"})
    )

    assert response.status_code == 413
    assert body_of(response) == {"error": "request_too_large"}


@pytest.mark.asyncio
async def test_oversized_body_is_rejected_without_content_length(monkeypatch):
    monkeypatch.setattr(main, "SENTIMENT_MAX_BODY_BYTES", 16)
    response = await main.sentiment_route(make_request(b'{"review": "' + b"x" * 100 + b'"}'))

    assert response.status_code == 413
    assert body_of(response) == {"error": "request_too_large"}


@pytest.mark.parametrize("payload", [b"[]", b'"text"', b"null", b"123", b"true"])
@pytest.mark.asyncio
async def test_non_object_json_is_a_client_error(payload, api_client):
    async with api_client as client:
        response = await client.post(
            "/api/v1/checkSentiment", content=payload, headers={"Content-Type": "application/json"}
        )

    assert response.status_code == 400, response.text
    assert response.json() == {"error": "invalid_json"}


@pytest.mark.parametrize("reviews", [["bad"], [{"id": "1"}, "bad"], "not-a-list", None, {"id": "1"}])
@pytest.mark.asyncio
async def test_invalid_batch_is_a_client_error(reviews, api_client):
    async with api_client as client:
        response = await client.post("/api/v1/checkSentiment", json={"reviews": reviews})

    assert response.status_code == 400, response.text
    assert response.json() == {"error": "invalid_batch"}


@pytest.mark.asyncio
async def test_oversized_batch_is_rejected(monkeypatch, api_client):
    monkeypatch.setattr(main, "MAX_SENTIMENT_BATCH", 2)
    async with api_client as client:
        response = await client.post(
            "/api/v1/checkSentiment", json={"reviews": [{"id": "1"}, {"id": "2"}, {"id": "3"}]}
        )

    assert response.status_code == 400
    assert response.json()["error"] == "batch_too_large"


@pytest.mark.asyncio
async def test_empty_batch_needs_no_ai_configuration(monkeypatch, api_client):
    monkeypatch.setattr(sentiment_service, "AI_MODEL", "")

    async with api_client as client:
        response = await client.post("/api/v1/checkSentiment", json={"reviews": []})

    assert response.status_code == 200
    assert response.json() == {"results": []}


@pytest.mark.asyncio
async def test_missing_ai_configuration_is_503(monkeypatch, api_client):
    monkeypatch.setattr(sentiment_service, "AI_API_KEY", "")

    async with api_client as client:
        response = await client.post("/api/v1/checkSentiment", json={"review": "Врач помог"})

    assert response.status_code == 503
    assert response.json() == {"error": "sentiment_unavailable"}


@pytest.mark.parametrize("payload", [{}, {"review": ""}, {"review": "   "}, {"review": 5}, {"review": None}])
@pytest.mark.asyncio
async def test_missing_review_is_400_even_without_ai(payload, monkeypatch, api_client):
    monkeypatch.setattr(sentiment_service, "AI_MODEL", "")

    async with api_client as client:
        response = await client.post("/api/v1/checkSentiment", json=payload)

    assert response.status_code == 400, response.text
    assert response.json() == {"error": "review_missing"}


@pytest.mark.parametrize(("error", "status", "code"), [
    (sentiment_service.SentimentRateLimitedError("slow down"), 429, "ai_rate_limited"),
    (sentiment_service.SentimentUpstreamError("provider down"), 502, "ai_api_error"),
    (sentiment_service.SentimentResponseError("bad json"), 502, "ai_invalid_response"),
    (sentiment_service.SentimentUnavailableError("not configured"), 503, "sentiment_unavailable"),
])
@pytest.mark.asyncio
async def test_sentiment_errors_map_to_http_statuses(error, status, code, monkeypatch, api_client):
    monkeypatch.setattr(main, "check_review_sentiment", AsyncMock(side_effect=error))
    monkeypatch.setattr(main, "check_batch_reviews_sentiment", AsyncMock(side_effect=error))

    async with api_client as client:
        single = await client.post("/api/v1/checkSentiment", json={"review": "Врач помог"})
        batch = await client.post("/api/v1/checkSentiment", json={"reviews": [{"id": "1", "text": "x"}]})

    assert single.status_code == batch.status_code == status
    assert single.json()["error"] == batch.json()["error"] == code


@pytest.mark.asyncio
async def test_unexpected_sentiment_failure_is_500(monkeypatch, api_client):
    monkeypatch.setattr(main, "check_review_sentiment", AsyncMock(side_effect=RuntimeError("boom")))

    async with api_client as client:
        response = await client.post("/api/v1/checkSentiment", json={"review": "Врач помог"})

    assert response.status_code == 500
    assert response.json() == {"error": "sentiment_error"}
