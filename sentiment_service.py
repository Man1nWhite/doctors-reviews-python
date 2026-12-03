from __future__ import annotations

import json
import logging
import os
from typing import List

from dotenv import load_dotenv
from openai import APIError, AsyncOpenAI, RateLimitError

load_dotenv()

AI_API_URL = os.getenv("AI_API_URL")
AI_API_KEY = os.getenv("AI_API_KEY")
AI_MODEL = os.getenv("AI_MODEL")
AI_TIMEOUT_SECONDS = float(os.getenv("AI_TIMEOUT_SECONDS", "30"))

SENTIMENT_LABELS = frozenset({"positive", "negative", "neutral"})

logger = logging.getLogger(__name__)


class SentimentError(RuntimeError):
    """Base class for sentiment failures; main.py maps status_code/code to the HTTP response."""

    status_code = 502
    code = "sentiment_error"

    def __init__(self, message: str, *, status_code: int | None = None):
        super().__init__(message)
        if status_code is not None:
            self.status_code = status_code


class SentimentUnavailableError(SentimentError):
    status_code = 503
    code = "sentiment_unavailable"


class SentimentRateLimitedError(SentimentError):
    status_code = 429
    code = "ai_rate_limited"


class SentimentUpstreamError(SentimentError):
    status_code = 502
    code = "ai_api_error"


class SentimentResponseError(SentimentError):
    status_code = 502
    code = "ai_invalid_response"


def normalize_base_url(url: str | None) -> str | None:
    if not url:
        return url
    normalized = url.rstrip("/")
    if normalized.endswith("/chat/completions"):
        normalized = normalized.removesuffix("/chat/completions")
    return normalized


def ai_configured() -> bool:
    """Single source of truth for "can we call the provider at all?"."""
    return bool(AI_API_KEY and AI_API_URL and AI_MODEL)


client = AsyncOpenAI(
    base_url=normalize_base_url(AI_API_URL),
    api_key=AI_API_KEY or "not-configured",
    max_retries=3,
    # The SDK default is 10 minutes, which keeps a request slot far longer than any caller waits.
    timeout=AI_TIMEOUT_SECONDS,
)


async def close_sentiment_client() -> None:
    """Release the shared HTTP client; safe to call more than once."""
    await client.close()


def _clean_markdown_noise(content: str) -> str:
    if "```" not in content:
        return content.strip()
    cleaned = content.replace("```json", "").replace("```JSON", "").replace("```", "")
    return cleaned.strip()


def _normalize_label(value: object) -> str:
    if isinstance(value, str) and value.strip().lower() in SENTIMENT_LABELS:
        return value.strip().lower()
    return "unknown"


async def check_batch_reviews_sentiment(reviews_data: List[dict]) -> dict:
    """Send a batch of reviews to the AI provider in one request and return a label per review.

    Raises SentimentError subclasses instead of returning error dicts, so the HTTP layer can
    pick the right status code (503 not configured, 429 rate limited, 502 upstream/invalid).
    """
    if not reviews_data:
        return {"results": []}
    if not ai_configured():
        raise SentimentUnavailableError("AI provider is not configured")
    for item in reviews_data:
        if not isinstance(item, dict):
            raise ValueError("Each review must be a JSON object")

    # json.dumps handles quoting, slashes and control characters, so the prompt stays valid JSON.
    prompt_items = [
        {"id": str(item.get("id", "")), "text": " ".join(str(item.get("text", "")).splitlines())}
        for item in reviews_data
    ]
    reviews_json_str = json.dumps(prompt_items, ensure_ascii=False, indent=2)

    system_prompt = "You are a sentiment analysis assistant. You respond ONLY with valid JSON."
    user_prompt = f"""
Analyze the sentiment of the reviews provided below.
For each review, determine if it is 'positive', 'negative', or 'neutral'.

Input Data:
{reviews_json_str}

Output Format:
Return a JSON object where keys are the review IDs and values are the sentiment strings.
Example:
{{
  "1": "positive",
  "2": "negative"
}}

Do not add any markdown formatting (like ```json). Just the raw JSON string.
"""

    try:
        completion = await client.chat.completions.create(
            model=AI_MODEL,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            response_format={"type": "json_object"},
            extra_headers={
                "HTTP-Referer": "https://doctors-reviews.local",  # Optional
                "X-Title": "Doctors Reviews App",  # Optional
            },
        )
    except RateLimitError as error:
        logger.error("AI API rate limit error: %s", error)
        raise SentimentRateLimitedError(f"AI provider rate limit: {error}") from error
    except APIError as error:
        logger.error("AI API error: %s", error)
        raise SentimentUpstreamError(f"AI provider error: {error}") from error

    content_str = completion.choices[0].message.content if completion.choices else None
    logger.info("AI batch response: %s", content_str)
    if not isinstance(content_str, str) or not content_str.strip():
        raise SentimentResponseError("AI provider returned an empty response")

    try:
        sentiment_map = json.loads(_clean_markdown_noise(content_str))
    except json.JSONDecodeError as error:
        logger.error("Failed to parse AI JSON response: %s", content_str)
        raise SentimentResponseError("AI response was not valid JSON") from error
    if not isinstance(sentiment_map, dict):
        logger.error("AI response is not a JSON object: %s", content_str)
        raise SentimentResponseError("AI response must be a JSON object")

    results = [
        {"id": str(item.get("id")), "sentiment": _normalize_label(sentiment_map.get(str(item.get("id")), "unknown"))}
        for item in reviews_data
    ]
    return {"results": results}


async def check_review_sentiment(text: str) -> str:
    """Wrapper around the batch mechanism so single and batch requests share one code path."""
    result = await check_batch_reviews_sentiment([{"id": "single", "text": text}])
    return result["results"][0]["sentiment"]
