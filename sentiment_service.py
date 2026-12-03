import os
import json
import logging
from typing import List
from dotenv import load_dotenv
from openai import AsyncOpenAI, APIError, RateLimitError

load_dotenv()

AI_API_URL = os.getenv("AI_API_URL")
AI_API_KEY = os.getenv("AI_API_KEY")
AI_MODEL = os.getenv("AI_MODEL")


class SentimentError(Exception):
    status_code = 502
    code = "ai_api_error"


class SentimentUnavailable(SentimentError):
    status_code = 503
    code = "sentiment_unavailable"


class SentimentRateLimited(SentimentError):
    status_code = 429
    code = "ai_rate_limited"


class SentimentAPIError(SentimentError):
    code = "ai_api_error"


class SentimentInvalidResponse(SentimentError):
    code = "ai_invalid_response"


def normalize_base_url(url: str | None) -> str | None:
    if not url:
        return url
    normalized = url.rstrip("/")
    if normalized.endswith("/chat/completions"):
        normalized = normalized.removesuffix("/chat/completions")
    return normalized


client: AsyncOpenAI | None = None

async def close_sentiment_client() -> None:
    """Close the provider connection pool; recreate it on the next request."""
    global client
    if client is not None:
        old_client, client = client, None
        await old_client.close()


def _get_client() -> AsyncOpenAI:
    global client
    if client is None:
        client = AsyncOpenAI(
            base_url=normalize_base_url(AI_API_URL),
            api_key=AI_API_KEY or "not-configured",
            max_retries=3,
            timeout=float(os.getenv("AI_TIMEOUT_SECONDS", "30")),
        )
    return client


async def check_batch_reviews_sentiment(reviews_data: List[dict]) -> dict:
    """
    Отправляет пакет отзывов в AI одним запросом и получает JSON-ответ.
    """
    if not reviews_data:
        return {"results": []}

    # Подготовка данных для промпта через json.dumps, чтобы корректно экранировать кавычки, слэши и управляющие символы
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
        completion = await _get_client().chat.completions.create(
            model=AI_MODEL,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt}
            ],
            response_format={"type": "json_object"},
            extra_headers={
                "HTTP-Referer": "https://doctors-reviews.local", # Optional
                "X-Title": "Doctors Reviews App", # Optional
            }
        )

        content_str = completion.choices[0].message.content if completion.choices else None

        # Попытка распарсить JSON из ответа
        try:
            # Иногда модели добавляют ```json ... ```, убираем их на всякий случай
            if not isinstance(content_str, str):
                raise ValueError("Missing AI response")
            if "```" in content_str:
                content_str = content_str.replace("```json", "").replace("```", "").strip()
            
            sentiment_map = json.loads(content_str)
            if not isinstance(sentiment_map, dict):
                raise ValueError("AI response must be an object")
        except (ValueError, TypeError):
            logging.error("Failed to parse AI JSON response")
            raise SentimentInvalidResponse()

        # Формируем итоговый список результатов
        results = []
        for item in reviews_data:
            item_id = str(item.get("id", "")) # Совпадает с идентификатором в запросе к модели
            sentiment = sentiment_map.get(item_id, "unknown")
            sentiment = sentiment.strip().lower() if isinstance(sentiment, str) else "unknown"
            if sentiment not in {"positive", "negative", "neutral"}:
                sentiment = "unknown"
            results.append({"id": item_id, "sentiment": sentiment})
        
        return {"results": results}

    except SentimentError:
        raise
    except RateLimitError as exc:
        logging.warning("AI provider rate limited the request")
        raise SentimentRateLimited() from exc
    except APIError as exc:
        logging.warning("AI provider request failed: %s", type(exc).__name__)
        raise SentimentAPIError() from exc
    except Exception as exc:
        logging.warning("Sentiment analysis failed: %s", type(exc).__name__)
        raise SentimentAPIError() from exc


async def check_review_sentiment(text: str) -> str:
    result = await check_batch_reviews_sentiment([{"id": "single", "text": text}])
    return result["results"][0]["sentiment"]
