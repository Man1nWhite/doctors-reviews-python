from __future__ import annotations

from urllib.parse import urlsplit, urlunsplit

from lxml import etree, html

from .base import CollectorResult, EmptyResponseError, Platform, SourceBlockedError, normalize_review
from .browser import collect_with_browser
from .http_client import HTTPClient


def reviews_url(url: str) -> str:
    parts = urlsplit(url)
    path = parts.path.rstrip("/")
    if not path.endswith("/otzivi"):
        path += "/otzivi"
    return urlunsplit(parts._replace(path=path))


class ProdoctorovCollector:
    platform = Platform.PRODOCTOROV

    def __init__(self, http: HTTPClient):
        self.http = http

    async def collect(self, url: str, all_reviews: bool = False) -> CollectorResult:
        target = reviews_url(url) if all_reviews else url
        try:
            response = await self.http.get(target)
        except SourceBlockedError:
            return await collect_with_browser(target, self.platform, all_reviews)
        try:
            return parse_prodoctorov_page(response.text, all_reviews)
        except EmptyResponseError:
            return await collect_with_browser(target, self.platform, all_reviews)


def parse_prodoctorov_page(content: str, all_reviews: bool = False) -> CollectorResult:
    try:
        document = html.fromstring(content)
    except (etree.ParserError, ValueError) as exc:
        raise EmptyResponseError("Prodoctorov page is empty or invalid") from exc
    cards = document.xpath('//*[contains(concat(" ", normalize-space(@class), " "), " b-review-card ")]')
    if not cards:
        raise EmptyResponseError("Prodoctorov review cards are missing")
    reviews = []
    for card in cards if all_reviews else cards[:20]:
        body = card.xpath('.//div[@itemprop="reviewBody"]')
        author = card.xpath('.//*[contains(concat(" ", normalize-space(@class), " "), " b-review-card__author-link ")]')
        published = card.xpath('.//div[@itemprop="datePublished"]')
        comment = card.xpath('.//*[contains(concat(" ", normalize-space(@class), " "), " b-review-card__comment ")]')
        rating = card.xpath('.//meta[@itemprop="ratingValue"]')
        if not comment or not "".join(comment[0].itertext()).strip():
            continue
        reviews.append(normalize_review({
            "id": body[0].get("data", "") if body else "",
            "name": "".join(author[0].itertext()) if author else "",
            "date": published[0].get("content", "") if published else "",
            "date_beauty": "".join(published[0].itertext()) if published else "",
            "message": "".join(comment[0].itertext()),
            "rating": rating[0].get("content") if rating else None,
        }, Platform.PRODOCTOROV))
    if not reviews:
        raise EmptyResponseError("Prodoctorov review cards contain no reviews")
    title = " ".join("".join(document.xpath("//title/text()")).split())
    return CollectorResult(title=title, reviews=reviews)
