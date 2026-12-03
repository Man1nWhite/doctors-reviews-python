from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum
from typing import Any
from urllib.parse import urlparse
import ipaddress

from lxml import etree, html
from pydantic import BaseModel, ConfigDict, Field


MAX_URL_LENGTH = 2048


class Platform(str, Enum):
    SBERZDOROVIE = "sberzdorovie"
    PRODOCTOROV = "prodoctorov"


class CollectorError(Exception):
    status_code = 502
    code = "collector_error"

    def __init__(self, message: str, *, status_code: int | None = None):
        super().__init__(message)
        if status_code is not None:
            self.status_code = status_code


class InvalidURLError(CollectorError):
    status_code = 400
    code = "invalid_url"


class UnsupportedPlatformError(CollectorError):
    status_code = 400
    code = "unsupported_platform"


class SourceBlockedError(CollectorError):
    status_code = 503
    code = "source_blocked"


class EmptyResponseError(CollectorError):
    status_code = 502
    code = "empty_response"


class SourceHTTPError(CollectorError):
    code = "source_http_error"


class Review(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = ""
    name: str = ""
    date: str = ""
    date_beauty: str = ""
    message: str = ""
    rating: int = Field(default=0, ge=0)
    source: str = ""
    unrated: bool = False


class CollectorResult(BaseModel):
    title: str = ""
    reviews: list[Review] = Field(default_factory=list)

    def public(self) -> dict[str, Any]:
        items = []
        for review in self.reviews:
            data = review.model_dump(exclude={"unrated"})
            if review.unrated:
                data["unrated"] = True
            items.append(data)
        return {"title": self.title, "reviews": items}


@dataclass(frozen=True)
class SourceConfig:
    platform: Platform
    domains: tuple[str, ...]


SOURCE_CONFIGS = {
    Platform.SBERZDOROVIE: SourceConfig(Platform.SBERZDOROVIE, ("docdoc.ru", "sberhealth.ru")),
    Platform.PRODOCTOROV: SourceConfig(Platform.PRODOCTOROV, ("prodoctorov.ru",)),
}


def normalize_text(value: Any) -> str:
    return " ".join(str(value or "").split())


def normalize_date(value: Any) -> str:
    text = normalize_text(value)
    if not text:
        return ""
    for parser in (datetime.fromisoformat, date.fromisoformat):
        try:
            return parser(text.replace("Z", "+00:00")).date().isoformat()
        except (TypeError, ValueError):
            pass
    return text


def _is_rating_missing(value: Any) -> bool:
    if value is None or isinstance(value, bool):
        return True
    if isinstance(value, dict):
        inner = value.get("value")
        return inner is None or isinstance(inner, bool) or not str(inner).strip()
    return not str(value).strip()


def normalize_rating(value: Any) -> int:
    if isinstance(value, dict):
        try:
            number = float(str(value.get("value", "")).replace(",", ".").strip())
        except (TypeError, ValueError):
            return 0
        return max(0, int(round(number * 10)))
    try:
        number = float(str(value).replace(",", ".").strip())
    except (TypeError, ValueError):
        return 0
    if 0 < number <= 5:
        number *= 20
    return max(0, int(round(number)))


def normalize_review(raw: dict[str, Any], source: Platform | str) -> Review:
    published = raw.get("isoDate") or raw.get("date") or raw.get("datePublished", "")
    beauty = raw.get("date_beauty") or raw.get("dateBeauty") or raw.get("dateText") or raw.get("date") or published
    text = raw.get("message", raw.get("text", raw.get("body", "")))
    author = raw.get("name", raw.get("author", raw.get("authorName", "")))
    raw_rating = raw["rating"] if "rating" in raw else raw.get("ratingValue")
    unrated = bool(raw.get("unrated")) or _is_rating_missing(raw_rating)
    return Review(
        id=normalize_text(raw.get("id", raw.get("review_id", ""))),
        name=normalize_text(author),
        date=normalize_date(published),
        date_beauty=normalize_text(beauty),
        message=normalize_text(text),
        rating=0 if unrated else normalize_rating(raw_rating),
        source=source.value if isinstance(source, Platform) else str(source),
        unrated=unrated,
    )


def normalize_url(url: str, platform: Platform) -> str:
    """Single source of truth for URL shape validation.

    app.security.validate_url_shape delegates here, so the API, the collectors and the
    browser guard all enforce exactly the same rules (including the length limit).
    """
    if not isinstance(url, str) or len(url) > MAX_URL_LENGTH:
        raise InvalidURLError("URL is missing or too long")
    parsed = urlparse(url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None or parsed.password is not None:
        raise InvalidURLError("URL must use http or https")
    try:
        port = parsed.port
    except ValueError as error:
        raise InvalidURLError("URL port is not allowed") from error
    if port not in (None, 80, 443):
        raise InvalidURLError("URL port is not allowed")
    host = parsed.hostname.lower().rstrip(".")
    config = SOURCE_CONFIGS.get(platform)
    if not config or not any(host == domain or host.endswith("." + domain) for domain in config.domains):
        raise InvalidURLError("URL domain is not allowed for selected platform")
    # Defence in depth: the allowlist above already rejects IP literals, so this only fires
    # if a domain allowlist ever gains an address. Public DNS is validated separately by
    # app.security.validate_public_dns (DNS rebinding), not here.
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return parsed._replace(fragment="").geturl()
    if not address.is_global:
        raise InvalidURLError("URL address is not public")
    return parsed._replace(fragment="").geturl()


def parse_html_document(content: str, *, source: str):
    """Parse an HTML document, turning empty/broken markup into EmptyResponseError.

    lxml raises lxml.etree.ParserError for '' and '   ', which is not a CollectorError and
    therefore escaped the collectors' EmptyResponseError -> browser fallback.
    """
    if not content or not content.strip():
        raise EmptyResponseError(f"{source} page is empty")
    try:
        return html.fromstring(content)
    except (etree.ParserError, ValueError) as error:
        raise EmptyResponseError(f"{source} page is not valid HTML") from error


def is_blocked_content(status_code: int, content: bytes | str) -> bool:
    if status_code in {403, 429, 503}:
        return True
    text = content.decode("utf-8", "ignore") if isinstance(content, bytes) else content
    lowered = text.lower()
    markers = ("captcha", "recaptcha", "проверка, что вы не робот", "access denied", "доступ ограничен", "вы заблокированы", "too many requests", "verify you are human")
    challenge_script = "servicepipe.tech/static/checkjs/"
    if not any(marker in lowered for marker in markers) and challenge_script not in lowered:
        return False
    try:
        document = html.fromstring(text)
    except (etree.ParserError, ValueError):
        return True
    lowered = " ".join(document.xpath("//text()[not(ancestor::script or ancestor::style or ancestor::template)]")).lower()
    lowered = " ".join(lowered.split())
    if any(marker in lowered for marker in markers):
        return True
    scripts = [source.lower() for source in document.xpath("//script/@src")]
    # The ServicePipe image captcha has no generic marker in its visible text; only its script bundle identifies it.
    if any("sp_rotated_captcha/" in source for source in scripts):
        return True
    return not lowered and any(challenge_script in source for source in scripts)
