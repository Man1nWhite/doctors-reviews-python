import json
from unittest.mock import Mock

import httpx
import pytest

from collectors.base import CollectorResult, EmptyResponseError, Platform, SourceBlockedError, SourceHTTPError, normalize_rating, normalize_review, normalize_url
from collectors.http_client import HTTPClient
from collectors.prodoctorov import ProdoctorovCollector
from collectors.sberzdorovie import SberZdorovieCollector
from collectors.sberzdorovie import parse_sber_page


async def noop_validator(url):
    return None


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("5", 100),
        ("4.5", 90),
        ("1", 20),
        (0, 0),
        ({"value": 5}, 50),
        ({"value": 10, "label": "Отлично"}, 100),
        (None, 0),
    ],
)
def test_normalize_rating(value, expected):
    assert normalize_rating(value) == expected


def test_normalize_url_whitelist():
    assert normalize_url("https://docdoc.ru/doctor/a#x", Platform.SBERZDOROVIE) == "https://docdoc.ru/doctor/a"
    with pytest.raises(Exception):
        normalize_url("http://localhost/x", Platform.SBERZDOROVIE)


@pytest.mark.asyncio
async def test_sber_parser(mock_client):
    payload = {"props": {"pageProps": {"preloadedState": {"doctorPage": {"doctor": {"id": 1, "reviewsForSeo": [{"id": 1, "name": " Ann ", "isoDate": "2025-01-02T12:00:00Z", "date": "2 января", "text": " Good ", "rating": {"value": 10, "label": "Отлично"}}]}}}}}}
    transport = mock_client(lambda request: httpx.Response(200, text=f'<title>Doctor</title><script id="__NEXT_DATA__" type="application/json">{json.dumps(payload)}</script>'))
    async with HTTPClient(("docdoc.ru",), client=transport, url_validator=noop_validator) as client:
        result = await SberZdorovieCollector(client).collect("https://docdoc.ru/doctor/a")
    assert result.title == "Doctor"
    assert result.reviews[0].message == "Good"
    assert result.reviews[0].date == "2025-01-02"
    assert result.reviews[0].date_beauty == "2 января"
    assert result.reviews[0].rating == 100


@pytest.mark.asyncio
async def test_prodoctorov_parser(mock_client, monkeypatch):
    content = '<title>Отзывы врача</title><div class="b-review-card"><div itemprop="reviewBody" data="r1"></div><a class="b-review-card__author-link">Анна</a><div itemprop="datePublished" content="2025-01-02">2 января</div><div class="b-review-card__comment">Внимательный врач</div><meta itemprop="ratingValue" content="5"></div>'
    transport = mock_client(lambda request: httpx.Response(200, text=content))
    monkeypatch.setattr("collectors.prodoctorov.collect_with_browser", pytest.fail)
    async with HTTPClient(("prodoctorov.ru",), client=transport, url_validator=noop_validator) as client:
        result = await ProdoctorovCollector(client).collect("https://prodoctorov.ru/doctor/a")
    assert result.title == "Отзывы врача"
    assert result.reviews[0].id == "r1"
    assert result.reviews[0].name == "Анна"
    assert result.reviews[0].message == "Внимательный врач"
    assert result.reviews[0].rating == 100
    assert result.reviews[0].unrated is False


@pytest.mark.asyncio
async def test_prodoctorov_unrated_vs_zero_rating(mock_client, monkeypatch):
    content = (
        '<title>Отзывы врача</title>'
        '<div class="b-review-card">'
        '<div itemprop="reviewBody" data="r-unrated"></div>'
        '<div class="b-review-card__comment">Положительный отзыв без оценки</div>'
        '</div>'
        '<div class="b-review-card">'
        '<div itemprop="reviewBody" data="r-zero"></div>'
        '<div class="b-review-card__comment">Ужасно</div>'
        '<meta itemprop="ratingValue" content="0">'
        '</div>'
    )
    transport = mock_client(lambda request: httpx.Response(200, text=content))
    monkeypatch.setattr("collectors.prodoctorov.collect_with_browser", pytest.fail)
    async with HTTPClient(("prodoctorov.ru",), client=transport, url_validator=noop_validator) as client:
        result = await ProdoctorovCollector(client).collect("https://prodoctorov.ru/doctor/a")
    assert len(result.reviews) == 2
    assert result.reviews[0].rating == 0
    assert result.reviews[0].unrated is True
    assert result.reviews[1].rating == 0
    assert result.reviews[1].unrated is False
    public = result.public()["reviews"]
    assert public[0]["unrated"] is True
    assert "unrated" not in public[1]


@pytest.mark.asyncio
async def test_prodoctorov_browser_fallback(monkeypatch, mock_client):
    transport = mock_client(lambda request: httpx.Response(200, text='<script src="https://servicepipe.tech/static/checkjs/x.js"></script>'))
    expected = CollectorResult(title="Doctor")
    called = []

    async def fallback(url, platform, all_reviews):
        called.append((url, platform, all_reviews))
        return expected

    monkeypatch.setattr("collectors.prodoctorov.collect_with_browser", fallback)
    async with HTTPClient(("prodoctorov.ru",), client=transport, url_validator=noop_validator) as client:
        result = await ProdoctorovCollector(client).collect("https://prodoctorov.ru/doctor/a", True)

    assert result == expected
    assert called == [("https://prodoctorov.ru/doctor/a/otzivi", Platform.PRODOCTOROV, True)]


@pytest.mark.asyncio
async def test_block_detection(mock_client):
    transport = mock_client(lambda request: httpx.Response(403, text="captcha"))
    async with HTTPClient(("docdoc.ru",), client=transport, url_validator=noop_validator) as client:
        with pytest.raises(SourceBlockedError):
            await client.get("https://docdoc.ru/doctor/a")


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["reviewsForSeo", "reviews"])
async def test_sber_current_next_data_ignores_captcha_configuration(mock_client, field):
    state = {
        "doctorPage": {"doctor": {"id": 1}},
        "doctorReviews": {field: [{"id": 1, "name": "Анна", "text": "Внимательный врач"}], "totalReviewCount": 1},
        "captchaEnabled": True,
    }
    payload = {"props": {"pageProps": {"preloadedState": state}}}
    content = f'<title>Отзывы врача</title><script src="/recaptcha.js"></script><script id="__NEXT_DATA__">{json.dumps(payload, ensure_ascii=False)}</script>'
    transport = mock_client(lambda request: httpx.Response(200, text=content))

    async with HTTPClient(("docdoc.ru",), client=transport, url_validator=noop_validator) as client:
        result = await SberZdorovieCollector(client).collect("https://docdoc.ru/doctor/a")

    assert result.title == "Отзывы врача"
    assert result.reviews[0].name == "Анна"
    assert result.reviews[0].message == "Внимательный врач"


@pytest.mark.asyncio
@pytest.mark.parametrize("all_reviews", [False, True])
async def test_more_reviews_uses_shared_session_and_validates_url(mock_client, all_reviews):
    source_url = "https://ekb.docdoc.ru/doctor/a"
    state = {
        "doctorPage": {"doctor": {"id": 42}},
        "doctorReviews": {"reviewsForSeo": [{"id": 1, "text": "First"}], "totalReviewCount": 2},
    }
    payload = {"props": {"pageProps": {"preloadedState": state}}}
    validated = []

    async def validator(url):
        validated.append(url)

    def handle(request):
        assert str(request.url) in validated
        if request.url.path == "/doctor/a":
            return httpx.Response(200, text=f'<script id="__NEXT_DATA__">{json.dumps(payload)}</script>', headers={"Set-Cookie": "session=shared; Domain=.docdoc.ru; Path=/"})
        assert request.url.host == "docdoc.ru"
        assert request.url.path == "/doctors/moreReviews"
        assert dict(request.url.params) == {"isHiddenDoctor": "0", "offset": "1", "doctorId": "42", "reviewsSort": "new"}
        assert request.headers["Cookie"] == "session=shared"
        assert request.headers["Referer"] == source_url
        assert request.headers["Origin"] == "https://ekb.docdoc.ru"
        assert request.headers["Sec-Fetch-Mode"] == "cors"
        return httpx.Response(200, json={"reviews": [{"id": 2, "text": "Second"}]})

    handler = Mock(side_effect=handle)
    async with HTTPClient(("docdoc.ru",), client=mock_client(handler), url_validator=validator) as client:
        result = await SberZdorovieCollector(client).collect(source_url, all_reviews=all_reviews)

    assert [review.message for review in result.reviews] == (["First", "Second"] if all_reviews else ["First"])
    assert handler.call_count == len(validated) == (2 if all_reviews else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("response, error", [
    (httpx.Response(429, text="Too many requests"), SourceBlockedError),
    (httpx.Response(200, text="not JSON"), EmptyResponseError),
    (httpx.Response(200, json={"reviews": None}), EmptyResponseError),
])
async def test_more_reviews_errors_are_not_silently_ignored(mock_client, response, error):
    state = {
        "doctorPage": {"doctor": {"id": 42}},
        "doctorReviews": {"reviewsForSeo": [{"text": "First"}], "totalReviewCount": 2},
    }
    payload = {"props": {"pageProps": {"preloadedState": state}}}

    def handler(request):
        if request.url.path == "/doctor/a":
            return httpx.Response(200, text=f'<script id="__NEXT_DATA__">{json.dumps(payload)}</script>')
        return response

    transport = mock_client(handler)
    async with HTTPClient(("docdoc.ru",), client=transport, url_validator=noop_validator) as client:
        with pytest.raises(error):
            await SberZdorovieCollector(client).collect("https://docdoc.ru/doctor/a", all_reviews=True)


def test_sber_not_found_page_is_reported_as_404():
    payload = {"page": "/404", "props": {"pageProps": {}}}
    content = f'<title>404 — Страница не найдена</title><script id="__NEXT_DATA__">{json.dumps(payload)}</script>'

    with pytest.raises(SourceHTTPError) as error:
        parse_sber_page(content)

    assert error.value.status_code == 404


@pytest.mark.parametrize(("html_title", "seo", "expected"), [
    ("", {"head": {"title": " Врач –  отзывы | СберЗдоровье "}}, "Врач – отзывы | СберЗдоровье"),
    ("Заголовок страницы", {"head": {"title": "SEO"}}, "Заголовок страницы"),
    ("", ["unexpected"], ""),
])
def test_sber_title_falls_back_to_seo_data(html_title, seo, expected):
    payload = {"props": {"pageProps": {"seo": seo, "preloadedState": {"doctorPage": {"doctor": {"id": 1}}, "doctorReviews": {"reviewsForSeo": []}}}}}
    content = f'<title>{html_title}</title><script id="__NEXT_DATA__">{json.dumps(payload, ensure_ascii=False)}</script>'

    result, _, _ = parse_sber_page(content)

    assert result.title == expected


@pytest.mark.parametrize("content", ["", "   "])
def test_empty_html_raises_empty_response(content):
    from collectors.base import EmptyResponseError
    from collectors.sberzdorovie import parse_sber_page
    from collectors.prodoctorov import parse_prodoctorov_page
    for parser in (parse_sber_page, parse_prodoctorov_page):
        with pytest.raises(EmptyResponseError):
            parser(content)


def test_prodoctorov_reviews_url_preserves_query():
    from main import modify_url_for_platform
    from collectors.prodoctorov import reviews_url
    url = "https://prodoctorov.ru/moskva/vrach/123/?a=1"
    expected = "https://prodoctorov.ru/moskva/vrach/123/otzivi?a=1"
    assert modify_url_for_platform(url, Platform.PRODOCTOROV, True) == expected
    assert reviews_url(expected) == expected


@pytest.mark.asyncio
async def test_sber_paginates_and_deduplicates(mock_client):
    state = {"doctorPage": {"doctor": {"id": 42}}, "doctorReviews": {
        "reviewsForSeo": [{"id": 1, "text": "First"}], "totalReviewCount": 4}}
    payload = {"props": {"pageProps": {"preloadedState": state}}}
    offsets = []
    def handler(request):
        if request.url.path == "/doctor/a":
            return httpx.Response(200, text=f'<script id="__NEXT_DATA__">{json.dumps(payload)}</script>')
        offset = int(request.url.params["offset"])
        offsets.append(offset)
        pages = {1: [{"id": 1, "text": "First"}, {"id": 2, "text": "Second"}],
                 3: [{"id": 3, "text": "Third"}]}
        return httpx.Response(200, json={"reviews": pages[offset]})
    async with HTTPClient(("docdoc.ru",), client=mock_client(handler), url_validator=noop_validator) as client:
        result = await SberZdorovieCollector(client).collect("https://docdoc.ru/doctor/a", all_reviews=True)
    assert offsets == [1, 3]
    assert [review.id for review in result.reviews] == ["1", "2", "3"]


@pytest.mark.asyncio
async def test_sber_repeated_page_stops_with_error(mock_client):
    from collectors.sberzdorovie import _load_more_reviews
    transport = mock_client(lambda request: httpx.Response(200, json={"reviews": [{"id": 1, "text": "First"}]}))
    async with HTTPClient(("docdoc.ru",), client=transport, url_validator=noop_validator) as client:
        with pytest.raises(EmptyResponseError, match="no new reviews"):
            await _load_more_reviews(client, 42, 1, "https://docdoc.ru/doctor/a", 100, [normalize_review({"id": 1, "text": "First"}, Platform.SBERZDOROVIE)])


@pytest.mark.asyncio
@pytest.mark.parametrize("cap", [0, 1])
async def test_sber_does_not_fetch_more_when_initial_result_reaches_cap(mock_client, cap):
    state = {"doctorPage": {"doctor": {"id": 42}}, "doctorReviews": {
        "reviewsForSeo": [{"id": 1, "text": "First"}], "totalReviewCount": 1000}}
    payload = {"props": {"pageProps": {"preloadedState": state}}}
    handler = Mock(return_value=httpx.Response(200, text=f'<script id="__NEXT_DATA__">{json.dumps(payload)}</script>'))
    async with HTTPClient(("docdoc.ru",), client=mock_client(handler), url_validator=noop_validator) as client:
        result = await SberZdorovieCollector(client, max_reviews=cap).collect("https://docdoc.ru/doctor/a", all_reviews=True)
    assert len(result.reviews) == cap
    assert handler.call_count == 1
