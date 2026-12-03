import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from collectors.base import CollectorResult, InvalidURLError, Platform, SourceBlockedError, SourceHTTPError
from collectors.browser import (
    BrowserNavigationError,
    _proxy_label,
    BrowserUnavailableError,
    CamoufoxClient,
    _BrowserRequests,
    _camoufox_proxy,
    close_browser,
    collect_with_browser,
)
from collectors.http_client import ResponseTooLargeError


SBER_URL = "https://docdoc.ru/doctor/a"
PRO_URL = "https://prodoctorov.ru/doctor/a"
PRO_HTML = '<title>Врач</title><div class="b-review-card"><div itemprop="reviewBody" data="1"></div><div class="b-review-card__comment">Хороший врач</div></div>'


def sber_html(total=1):
    data = {"props": {"pageProps": {"preloadedState": {
        "doctorPage": {"doctor": {"id": 42}},
        "doctorReviews": {"reviewsForSeo": [{"id": 1, "text": "Хороший врач"}], "totalReviewCount": total},
    }}}}
    return '<title>Врач</title><script id="__NEXT_DATA__">' + json.dumps(data, ensure_ascii=False) + '</script>'


class FakePage:
    def __init__(self, content, status=200):
        self.url = "about:blank"
        self.main_frame = object()
        self.status = status
        self.content = AsyncMock(return_value=content)
        self.screenshot = AsyncMock()
        self.close = AsyncMock()
        self.wait_for_selector = AsyncMock()
        self.evaluate = AsyncMock()
        self.guard = None

    async def route(self, pattern, guard):
        self.guard = guard

    async def request(self, url, *, main=True, resource_type="document"):
        request = SimpleNamespace(
            url=url,
            frame=self.main_frame if main else object(),
            resource_type=resource_type,
            is_navigation_request=lambda: main,
        )
        route = SimpleNamespace(abort=AsyncMock(), continue_=AsyncMock())
        await self.guard(route, request)
        return route

    async def goto(self, url, **kwargs):
        self.url = url
        route = await self.request(url)
        if route.abort.called:
            raise RuntimeError("Navigation aborted")
        return SimpleNamespace(status=self.status)


@pytest.fixture
def make_browser(tmp_path):
    def make(*pages, **options):
        context = SimpleNamespace(pages=[], on=Mock(), new_page=AsyncMock(side_effect=pages))
        manager = SimpleNamespace(__aenter__=AsyncMock(return_value=context), __aexit__=AsyncMock())
        factory = AsyncMock(return_value=manager)
        validator = options.pop("url_validator", AsyncMock())
        options.setdefault("proxy", "")
        # The production default is 2 s of settle time; unit tests never need it.
        options.setdefault("startup_delay", 0)
        client = CamoufoxClient(profile_dir=str(tmp_path / "profile"), factory=factory, url_validator=validator, **options)
        return client, context, manager, factory
    return make


@pytest.mark.asyncio
async def test_screenshots_are_disabled_by_default(make_browser, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    page = FakePage(sber_html())
    client, _, _, _ = make_browser(page)
    await client._save_debug_snapshot(page, Platform.SBERZDOROVIE, "test")
    assert not list(tmp_path.glob("screenshots/*"))
    await client.close()


@pytest.mark.asyncio
async def test_screenshots_use_screenshots_directory(make_browser, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    page = FakePage(sber_html())
    client, _, _, _ = make_browser(page, save_screenshots=True)
    await client._save_debug_snapshot(page, Platform.SBERZDOROVIE, "test")
    page.screenshot.assert_awaited_once()
    assert Path(page.screenshot.call_args.kwargs["path"]).parent == Path("screenshots")
    await client.close()


@pytest.mark.asyncio
async def test_browser_proxy_is_passed_to_camoufox(make_browser):
    page = FakePage(sber_html())
    client, _, _, factory = make_browser(page, proxy="http://proxy.example:8080")
    await client.collect(SBER_URL, Platform.SBERZDOROVIE)
    assert factory.call_args.kwargs["proxy"] == {"server": "http://proxy.example:8080"}
    assert factory.call_args.kwargs["geoip"] is True
    await client.close()


@pytest.mark.asyncio
async def test_browser_proxy_credentials_are_split_for_camoufox(make_browser):
    page = FakePage(sber_html())
    client, _, _, factory = make_browser(page, proxy="http://user:p%40ss@proxy.example:8080")
    await client.collect(SBER_URL, Platform.SBERZDOROVIE)
    assert factory.call_args.kwargs["proxy"] == {
        "server": "http://proxy.example:8080",
        "username": "user",
        "password": "p@ss",
    }
    await client.close()


@pytest.mark.parametrize(
    ("proxy", "expected"),
    [
        (None, None),
        ("", None),
        ("http://proxy.example", {"server": "http://proxy.example"}),
        ("http://proxy.example:8080", {"server": "http://proxy.example:8080"}),
        ("http://[::1]:8080", {"server": "http://[::1]:8080"}),
        ("http://[2001:db8::1]", {"server": "http://[2001:db8::1]"}),
        (
            "http://user:p%40ss@proxy.example:8080",
            {"server": "http://proxy.example:8080", "username": "user", "password": "p@ss"},
        ),
        ("socks5://127.0.0.1:1080", {"server": "socks5://127.0.0.1:1080"}),
    ],
)
def test_proxy_url_is_built_from_its_components(proxy, expected):
    assert _camoufox_proxy(proxy) == expected


@pytest.mark.parametrize("proxy", ["proxy.example:3128", "proxy.example", "http://", "http://proxy.example:notaport"])
def test_invalid_proxy_url_is_rejected(proxy):
    with pytest.raises(BrowserUnavailableError, match="Proxy URL"):
        _camoufox_proxy(proxy)


@pytest.mark.asyncio
async def test_collection_timeout_is_gateway_timeout(make_browser):
    page = FakePage(sber_html())
    page.goto = AsyncMock(side_effect=TimeoutError())
    client, _, _, _ = make_browser(page, timeout=5)
    with pytest.raises(SourceHTTPError) as error:
        await client.collect(SBER_URL, Platform.SBERZDOROVIE)
    assert error.value.status_code == 504
    assert not isinstance(error.value, SourceBlockedError)
    page.close.assert_awaited_once()
    await client.close()


@pytest.mark.asyncio
async def test_real_deadline_expiry_is_gateway_timeout(make_browser, monkeypatch):
    async def no_sleep(*args, **kwargs):
        return None

    monkeypatch.setattr("collectors.browser.asyncio.sleep", no_sleep)
    page = FakePage(sber_html())

    async def hang(*args, **kwargs):
        await asyncio.Event().wait()

    page.goto = hang
    client, _, _, _ = make_browser(page, timeout=0.05)
    with pytest.raises(SourceHTTPError) as error:
        await client.collect(SBER_URL, Platform.SBERZDOROVIE)
    assert error.value.status_code == 504
    page.close.assert_awaited_once()
    await client.close()


@pytest.mark.asyncio
async def test_configured_os_is_used_for_browser_fingerprint(make_browser, monkeypatch):
    page = FakePage(sber_html())
    client, _, _, factory = make_browser(page, fingerprint_os="linux")
    constructor = Mock(return_value=client)
    monkeypatch.setenv("BROWSER_OS", "linux")
    monkeypatch.setattr("collectors.browser.CamoufoxClient", constructor)
    try:
        result = await collect_with_browser(SBER_URL, Platform.SBERZDOROVIE)
        assert result.reviews
        assert constructor.call_args.kwargs["fingerprint_os"] == "linux"
        assert factory.call_args.kwargs["os"] == "linux"
    finally:
        await client.close()


def test_invalid_browser_os_is_rejected(make_browser):
    with pytest.raises(BrowserUnavailableError, match="BROWSER_OS"):
        make_browser(fingerprint_os="invalid")


@pytest.mark.asyncio
async def test_one_lazy_context_for_both_sources(make_browser):
    sber = FakePage(sber_html())
    pro = FakePage(PRO_HTML)
    client, context, manager, factory = make_browser(sber, pro)
    factory.assert_not_called()
    try:
        first = await client.collect(SBER_URL, Platform.SBERZDOROVIE)
        second = await client.collect(PRO_URL, Platform.PRODOCTOROV)
        assert first.reviews[0].message == second.reviews[0].message == "Хороший врач"
        assert first.reviews[0].source == "sberzdorovie"
        assert second.reviews[0].source == "prodoctorov"
        factory.assert_awaited_once()
        assert factory.call_args.kwargs["persistent_context"] is True
        assert factory.call_args.kwargs["os"] is None
        assert factory.call_args.kwargs["block_webgl"] is True
        assert factory.call_args.kwargs["geoip"] is False
        assert context.new_page.await_count == 2
        assert sber.wait_for_selector.call_args.kwargs["state"] == "attached"
        sber.close.assert_awaited_once()
        pro.close.assert_awaited_once()
    finally:
        await client.close()
    manager.__aexit__.assert_awaited_once()


@pytest.mark.asyncio
async def test_launch_does_not_close_restored_pages(make_browser):
    startup_page = FakePage(sber_html())
    result_page = FakePage(sber_html())
    client, context, _, _ = make_browser(result_page)
    context.pages.append(startup_page)
    try:
        await client.collect(SBER_URL, Platform.SBERZDOROVIE)
    finally:
        await client.close()
    startup_page.close.assert_not_awaited()
    result_page.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_parallel_requests_use_at_most_one_page(make_browser):
    entered, release = asyncio.Event(), asyncio.Event()
    first, second = FakePage(sber_html()), FakePage(PRO_HTML)

    async def wait(*args, **kwargs):
        entered.set()
        await release.wait()

    first.wait_for_selector.side_effect = wait
    client, context, _, factory = make_browser(first, second)
    one = asyncio.create_task(client.collect(SBER_URL, Platform.SBERZDOROVIE))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        two = asyncio.create_task(client.collect(PRO_URL, Platform.PRODOCTOROV))
        await asyncio.sleep(0)
        assert context.new_page.await_count == 1
        release.set()
        await asyncio.wait_for(asyncio.gather(one, two), 2)
        assert context.new_page.await_count == 2
        factory.assert_awaited_once()
    finally:
        release.set()
        await client.close()


@pytest.mark.asyncio
async def test_cancelled_request_closes_tab_and_keeps_context_usable(make_browser):
    entered = asyncio.Event()
    page, next_page = FakePage(sber_html()), FakePage(PRO_HTML)

    async def wait(*args, **kwargs):
        entered.set()
        await asyncio.Event().wait()

    page.wait_for_selector.side_effect = wait
    client, _, manager, factory = make_browser(page, next_page)
    task = asyncio.create_task(client.collect(SBER_URL, Platform.SBERZDOROVIE))
    await asyncio.wait_for(entered.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    page.close.assert_awaited_once()
    await client.collect(PRO_URL, Platform.PRODOCTOROV)
    factory.assert_awaited_once()
    await client.close()
    manager.__aexit__.assert_awaited_once()


@pytest.mark.asyncio
async def test_launch_failure_cleans_up_and_can_retry(make_browser):
    client, context, manager, factory = make_browser(FakePage(sber_html()))
    manager.__aenter__.side_effect = RuntimeError("browser executable missing")
    with pytest.raises(BrowserUnavailableError):
        await client.collect(SBER_URL, Platform.SBERZDOROVIE)
    manager.__aexit__.assert_awaited_once()
    manager.__aenter__.side_effect = None
    result = await client.collect(SBER_URL, Platform.SBERZDOROVIE)
    assert result.reviews
    assert factory.await_count == 2
    await client.close()


@pytest.mark.asyncio
async def test_closed_context_is_replaced(make_browser):
    client, context, manager, factory = make_browser(FakePage(sber_html()), FakePage(sber_html()))
    await client.collect(SBER_URL, Platform.SBERZDOROVIE)
    callback = context.on.call_args.args[1]
    callback()
    await client.collect(SBER_URL, Platform.SBERZDOROVIE)
    assert factory.await_count == 2
    manager.__aexit__.assert_awaited_once()
    await client.close()


@pytest.mark.asyncio
async def test_navigation_failure_logs_short_error_and_debug_traceback(make_browser, caplog):
    page = FakePage(sber_html())
    page.goto = AsyncMock(side_effect=RuntimeError("Page.goto: unknown error"))
    client, _, _, _ = make_browser(page)

    with caplog.at_level("DEBUG", logger="collectors.browser"):
        with pytest.raises(BrowserNavigationError, match="Page.goto: unknown error"):
            await client.collect(SBER_URL, Platform.SBERZDOROVIE)

    error_records = [record for record in caplog.records if record.levelname == "ERROR"]
    debug_records = [record for record in caplog.records if record.levelname == "DEBUG"]
    assert any(
        "platform=sberzdorovie" in record.message
        and "url=https://docdoc.ru/doctor/a" in record.message
        and "error_type=RuntimeError" in record.message
        and "reason=Page.goto: unknown error" in record.message
        for record in error_records
    )
    assert any(record.exc_info for record in debug_records)
    assert all(record.exc_info is None for record in error_records)
    await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [403, 429, 503])
async def test_browser_http_block_closes_page(make_browser, status):
    page = FakePage("Forbidden", status=status)
    client, _, _, _ = make_browser(page)
    with pytest.raises(SourceBlockedError) as error:
        await client.collect(SBER_URL, Platform.SBERZDOROVIE)
    assert error.value.status_code == status
    page.close.assert_awaited_once()
    page.wait_for_selector.assert_not_called()
    await client.close()


@pytest.mark.asyncio
async def test_browser_http_404_is_not_a_captcha(make_browser):
    page = FakePage("Not found", status=404)
    client, _, _, _ = make_browser(page)
    with pytest.raises(SourceHTTPError) as error:
        await client.collect(SBER_URL, Platform.SBERZDOROVIE)
    assert error.value.status_code == 404
    page.close.assert_awaited_once()
    await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("content", [
    '<script src="https://servicepipe.tech/static/checkjs/x.js"></script>',
    '<p>Мы хотим убедиться, что имеем дело именно с вами, а не с ботом.</p><script src="./sp_rotated_captcha/js/bundle.js"></script>',
])
async def test_selector_timeout_returns_controlled_source_error(make_browser, content):
    page = FakePage(content)
    page.wait_for_selector.side_effect = TimeoutError("verification not complete")
    client, _, _, _ = make_browser(page)
    with pytest.raises(SourceBlockedError) as error:
        await client.collect(SBER_URL, Platform.SBERZDOROVIE)
    assert error.value.status_code == 503
    page.close.assert_awaited_once()
    await client.close()


@pytest.mark.asyncio
async def test_selector_timeout_still_parses_loaded_page(make_browser):
    page = FakePage(sber_html())
    page.wait_for_selector.side_effect = TimeoutError("selector changed")
    client, _, _, _ = make_browser(page)
    result = await client.collect(SBER_URL, Platform.SBERZDOROVIE)
    assert result.reviews[0].message == "Хороший врач"
    page.close.assert_awaited_once()
    await client.close()


@pytest.mark.asyncio
async def test_browser_dom_size_limit(make_browser):
    page = FakePage(sber_html())
    client, _, _, _ = make_browser(page, max_response_bytes=8)
    with pytest.raises(ResponseTooLargeError):
        await client.collect(SBER_URL, Platform.SBERZDOROVIE)
    page.close.assert_awaited_once()
    await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("url", ["http://127.0.0.1/", "https://attacker.invalid/", "https://user:pass@docdoc.ru/", "https://docdoc.ru:8080/"])
async def test_invalid_url_does_not_launch_browser(make_browser, url):
    client, _, _, factory = make_browser()
    with pytest.raises(InvalidURLError):
        await client.collect(url, Platform.SBERZDOROVIE)
    factory.assert_not_called()


@pytest.mark.asyncio
async def test_private_dns_does_not_launch_browser(make_browser):
    validator = AsyncMock(side_effect=InvalidURLError("Private IP"))
    client, _, _, factory = make_browser(url_validator=validator)
    with pytest.raises(InvalidURLError):
        await client.collect(SBER_URL, Platform.SBERZDOROVIE)
    factory.assert_not_called()


@pytest.mark.asyncio
async def test_navigation_guard_and_heavy_resource_filter(make_browser):
    page = FakePage(sber_html())
    client, _, _, _ = make_browser(page)
    failures = []
    await client._install_routes(page, Platform.SBERZDOROVIE, SBER_URL, failures)
    external = await page.request("https://attacker.invalid/")
    external.abort.assert_awaited_once()
    assert isinstance(failures[0], InvalidURLError)
    video = await page.request("https://docdoc.ru/video.mp4", main=False, resource_type="media")
    video.abort.assert_awaited_once()
    allowed = await page.request("https://docdoc.ru/doctor/b")
    allowed.continue_.assert_awaited_once()
    client.url_validator.assert_awaited_once_with("https://docdoc.ru/doctor/b")


@pytest.mark.asyncio
async def test_more_reviews_use_same_browser_page(make_browser):
    page = FakePage(sber_html(total=2))
    page.evaluate.return_value = {"status": 200, "content": json.dumps({"reviews": [{"id": 2, "text": "Ещё отзыв"}]})}
    client, _, _, _ = make_browser(page)
    result = await client.collect(SBER_URL, Platform.SBERZDOROVIE, all_reviews=True)
    assert [review.message for review in result.reviews] == ["Хороший врач", "Ещё отзыв"]
    args = page.evaluate.call_args.args[1]
    assert "doctorId=42" in args["url"] and "offset=1" in args["url"]
    page.close.assert_awaited_once()
    await client.close()


@pytest.mark.asyncio
async def test_page_mode_does_not_fetch_additional_reviews(make_browser):
    page = FakePage(sber_html(total=2))
    client, _, _, _ = make_browser(page)
    result = await client.collect(SBER_URL, Platform.SBERZDOROVIE, all_reviews=False)
    assert len(result.reviews) == 1
    page.evaluate.assert_not_called()
    await client.close()


def test_startup_delay_defaults_to_two_seconds(make_browser):
    client, _, _, _ = make_browser(startup_delay=2.0)
    assert client.startup_delay == 2.0


def test_startup_delay_is_configurable_and_never_negative(make_browser):
    client, _, _, _ = make_browser(startup_delay=-5)
    assert client.startup_delay == 0.0


@pytest.mark.asyncio
async def test_startup_delay_is_awaited_before_collecting(make_browser, monkeypatch):
    calls = []

    async def fake_sleep(seconds):
        calls.append(seconds)

    monkeypatch.setattr("collectors.browser.asyncio.sleep", fake_sleep)
    client, _, _, _ = make_browser(FakePage(sber_html()), startup_delay=1.5)
    await client.collect(SBER_URL, Platform.SBERZDOROVIE)

    assert calls == [1.5]
    await client.close()


@pytest.mark.asyncio
async def test_zero_startup_delay_skips_the_sleep(make_browser, monkeypatch):
    calls = []

    async def fake_sleep(seconds):
        calls.append(seconds)

    monkeypatch.setattr("collectors.browser.asyncio.sleep", fake_sleep)
    client, _, _, _ = make_browser(FakePage(sber_html()))
    await client.collect(SBER_URL, Platform.SBERZDOROVIE)

    assert calls == []
    await client.close()


@pytest.mark.asyncio
async def test_startup_delay_is_read_from_the_environment(make_browser, monkeypatch):
    monkeypatch.setenv("BROWSER_STARTUP_DELAY_SECONDS", "0.25")
    client, _, _, _ = make_browser(FakePage(sber_html()))
    constructor = Mock(return_value=client)
    monkeypatch.setattr("collectors.browser.CamoufoxClient", constructor)

    try:
        await collect_with_browser(SBER_URL, Platform.SBERZDOROVIE)
    finally:
        monkeypatch.setattr("collectors.browser._browser", None)

    assert constructor.call_args.kwargs["startup_delay"] == 0.25


@pytest.mark.asyncio
async def test_chromium_only_flags_are_not_passed_to_camoufox(make_browser):
    page = FakePage(sber_html())
    client, _, _, factory = make_browser(page)

    await client.collect(SBER_URL, Platform.SBERZDOROVIE)

    assert "args" not in factory.call_args.kwargs
    await client.close()


@pytest.mark.asyncio
async def test_browser_requests_handle_a_null_body_stream(make_browser):
    page = FakePage(sber_html())
    page.evaluate.return_value = {"status": 204, "content": ""}
    client, _, _, _ = make_browser(page)

    response = await _BrowserRequests(client, page, Platform.SBERZDOROVIE).get(
        "https://docdoc.ru/doctors/moreReviews?offset=1"
    )

    assert response.status_code == 204
    assert response.text == ""
    assert "if (!response.body)" in page.evaluate.call_args.args[0]
    await client.close()


@pytest.mark.asyncio
async def test_close_and_collect_do_not_reuse_the_profile_dir_concurrently(make_browser, monkeypatch):
    class StubBrowser:
        def __init__(self):
            self.collect = AsyncMock(return_value=CollectorResult(title="stub"))

    page = FakePage(sber_html())
    client, _, _, _ = make_browser(page)
    close_started, release = asyncio.Event(), asyncio.Event()

    async def slow_close():
        close_started.set()
        await release.wait()

    client.close = slow_close
    constructor = Mock(return_value=StubBrowser())
    monkeypatch.setattr("collectors.browser._browser", client)
    monkeypatch.setattr("collectors.browser.CamoufoxClient", constructor)

    closing = asyncio.create_task(close_browser())
    await asyncio.wait_for(close_started.wait(), 5)
    collecting = asyncio.create_task(collect_with_browser(SBER_URL, Platform.SBERZDOROVIE))
    await asyncio.sleep(0.01)
    assert constructor.call_count == 0, "a new client must not start while the old one is still closing"

    release.set()
    await asyncio.wait_for(closing, 5)
    result = await asyncio.wait_for(collecting, 5)

    assert result.title == "stub"
    assert constructor.call_count == 1


@pytest.mark.parametrize("scheme", ["ftp", "file", "unix", "http+unix"])
def test_unsupported_proxy_scheme_fails_fast(scheme):
    """An unsupported scheme used to surface as an opaque 'Page.goto: <unknown error>'."""
    with pytest.raises(BrowserUnavailableError, match="not supported; use http, https or socks5"):
        _camoufox_proxy(f"{scheme}://proxy.example:8080")


@pytest.mark.parametrize("url", ["http://proxy.example:8080", "https://proxy.example", "socks5://proxy.example:1080"])
def test_supported_proxy_schemes_are_accepted(url):
    assert _camoufox_proxy(url) == {"server": url}


def test_socks_proxy_with_credentials_warns_once(caplog):
    with caplog.at_level("WARNING", logger="collectors.browser"):
        result = _camoufox_proxy("socks5://user:secret@proxy.example:1080")

    assert result["username"] == "user"
    assert "SOCKS proxy credentials may be ignored" in caplog.text


@pytest.mark.parametrize(
    ("proxy", "label"),
    [
        (None, "-"),
        ("", "-"),
        ("http://user:pass@proxy.example:8080", "http://proxy.example:8080"),
        ("http://proxy.example", "http://proxy.example"),
        ("socks5://[::1]:1080", "socks5://::1:1080"),
        ("http://proxy.example:notaport", "invalid"),
    ],
)
def test_proxy_label_never_leaks_credentials(proxy, label):
    assert _proxy_label(proxy) == label


@pytest.mark.asyncio
async def test_navigation_failure_logs_the_proxy_endpoint(make_browser, caplog):
    page = FakePage(sber_html())
    page.goto = AsyncMock(side_effect=RuntimeError("Page.goto: unknown error"))
    client, _, _, _ = make_browser(page, proxy="http://user:password@proxy.example:8080")

    with caplog.at_level("INFO", logger="collectors.browser"):
        with pytest.raises(BrowserNavigationError):
            await client.collect(SBER_URL, Platform.SBERZDOROVIE)

    assert "proxy=http://proxy.example:8080" in caplog.text
    assert "password" not in caplog.text
    await client.close()
