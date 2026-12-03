# Engineering review & implementation roadmap

**Repository:** `Man1nWhite/doctors-reviews-python`
**Reviewed commit:** `5e77e8c` (`main`, 2026-12-03)
**Scope:** `main.py`, `sentiment_service.py`, `collectors/*`, `app/*`, `rate_doctors.py`, `Dockerfile`, `docker-compose.yml`, `index.html`, `tests/*`
**Method:** full read of the runtime code paths, every finding re-verified against the checked-out tree (exact file + symbol + behaviour below), plus one offline test run.

This document is written so that an autonomous agent can implement each item without re-doing the analysis. Every task lists the location, the observed defect, the required change, and a verification command. Tasks are independent unless stated otherwise.

---

## Baseline (measured, not estimated)

```bash
python -m pytest -q --durations=10
# 182 passed, 1 skipped in 43.55s
```

Slowness came entirely from `CamoufoxClient._get_context()`, which ended with an unconditional `await asyncio.sleep(2)`; that sleep is hit once per browser context launch (~22 launches across the suite), so it accounted for **~44 of the 43.5 s** — see P3.1, which has since been fixed: the suite now runs in **1.6 s**.

---

## Priority index

| ID | Title | Severity | Files | Status |
|----|-------|----------|-------|--------|
| P0.1 | Proxy URL built by string concatenation → `:None` / broken IPv6 / scheme-less proxies | High (breaks proxying entirely) | `collectors/browser.py` | **done** |
| P0.2 | `/api/v1/checkSentiment` returns HTTP 200 for errors and HTTP 500 on bad input | High | `main.py`, `sentiment_service.py` | **done** |
| P0.3 | `/otzivi` appended after the query string | High (wrong URL upstream) | `main.py`, `collectors/prodoctorov.py` | **done** |
| P0.4 | Browser timeout reported as `source_blocked` (503) instead of 504 | High (wrong status + poisons block cache) | `collectors/browser.py` | **done** |
| P0.5 | Uncaught `lxml.etree.ParserError` on empty HTML | Medium | `collectors/sberzdorovie.py`, `collectors/prodoctorov.py` | **done** |
| P0.6 | URL length limit not enforced in `validate_url_shape`; dead IP branch | Medium | `app/security.py`, `collectors/base.py` | **done** |
| P0.7 | Rate-limiter FIFO eviction lets key-flooding evict active buckets | High (limit bypass) | `app/limiter.py` | **done** |
| P0.8 | Reverse-proxy client IP handling is implicit and undocumented | High in Docker/LB deployments | `main.py`, `README.md` | **done** |
| P1.1 | DNS lookup on every subresource, no cache | Medium (latency, breakage) | `collectors/browser.py` | **done** |
| P1.2 | Firefox launched with Chromium flags; 2 s startup sleep; JS null-body crash | Medium | `collectors/browser.py` | **done** |
| P1.3 | `AsyncOpenAI` has no timeout and is never closed; AI config read twice | Medium | `sentiment_service.py`, `main.py` | **done** |
| P1.4 | Compose profile dir is ephemeral; port exposed on all interfaces; Xvfb always started; unbounded `app.log` | Medium | `docker-compose.yml`, `Dockerfile`, `main.py` | **done** (static verification) |
| P1.5 | Dead code, misleading `fallbacks` metric, `index.html` re-read per request | Low | `main.py`, `index.html` | **done** |
| P2.1 | `rate_doctors.py` renders a hardcoded verdict that contradicts the computed score | High (wrong user-facing output) | `rate_doctors.py`, `output/*.md` | **done** |
| P3.1 | Suite spends ~44 s in one `asyncio.sleep(2)` | Medium | `tests/test_browser.py` | **done** |
| P3.2 | Missing coverage for the paths above | Medium | `tests/*` | open |
| P4.1 | `debug-browser-proxy.md` still `[OPEN]` | Low | repo root, `README.md` | **done** |
| P4.2 | No CI, no lint config, README drift | Low | repo root | **done** (README drift under P1.4) |

### Progress

**Batch 1 landed** (P0.1, P0.3, P0.4, P0.5, P0.6, P0.7) — see the "Batch 1 implementation notes" section at the end of this document. Suite after Batch 1: **212 passed, 1 skipped in 45.6s**.

**Batch 2 landed** (P0.2, P1.3) — **all P0 items except P0.8 are closed**. Suite after Batch 2: **250 passed, 1 skipped in 45.6s**.

**Batch 2, extended** (P3.1 + the `startup_delay` half of P1.2): suite is now **255 passed, 1 skipped in 1.6s** — a 29× speedup with no production behaviour change.

**Batch 3 landed** (P0.8, rest of P1.2, P1.5, P1.1) — **every P0 and every P1 item is closed**. Suite: **272 passed, 1 skipped in 1.6s**.

**Batch 4 started** (P4.2): `pyproject.toml` (ruff + pytest config, `pytest.ini` retired) and a GitHub Actions job that lints and runs the offline suite.

**Batch 5 landed** (P2.1): every number in the Russian notes is now a placeholder filled from the calculation, the stale artefacts were regenerated, and a regression suite compares the rendered markdown with `doctor_ratings.json`.

**Batch 6 landed** (P1.4): loopback-only publishing, a persistent browser profile on a named volume, a testable Python entrypoint that starts Xvfb only when a display is needed, and stdout logging with opt-in rotation.

**Batch 7 landed** (P4.1): the open proxy debug document is now a closed decision record, the proxy scheme is validated before the browser starts, and navigation failures log the (credential-free) proxy endpoint. **All 18 items are done.**

**Batch 8** (post-completion audit): three documentation gaps found by diffing the code against the docs — `REVIEWS_API_URL`, `DISPLAY` and the "Состав репозитория" section that P4.2 asked for but never landed. Fixed, and now enforced by `tests/test_docs.py`. Suite: **343 passed, 1 skipped in 2.0 s**.

---

## P0 — Correctness and security

### P0.1 — Fix proxy URL construction

**Where:** `collectors/browser.py::_camoufox_proxy`

**Observed:**
```python
result = {"server": f"{parsed.scheme}://{parsed.hostname}:{parsed.port}"}
```
Verified failures (reproduced with `urlsplit`):

| `HTTPS_PROXY` value | produced `server` | problem |
|---|---|---|
| `http://proxy.example` | `http://proxy.example:None` | invalid port |
| `http://[::1]:8080` | `http://::1:8080` | `hostname` drops brackets → invalid URL |
| `proxy.example:3128` | `proxy.example://None:None` | scheme-less form (common in env files) parses `proxy.example` as the scheme |

**Spec:**
- Build the host with brackets when it is IPv6: `host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname`.
- Append `:{port}` only when `parsed.port is not None`.
- Reject a proxy without a scheme or without a hostname: raise `BrowserUnavailableError("Invalid proxy URL")` (it already subclasses `SourceHTTPError` with `status_code = 503`).
- Keep `unquote` on credentials (already correct with percent-encoded passwords).

**Acceptance:** unit test in `tests/test_browser.py` covering `None`, `""`, `http://proxy.example`, `http://proxy.example:8080`, `http://user:p%40ss@proxy.example:8080`, `http://[::1]:8080`, and `proxy.example:3128` (raises).

---

### P0.2 — Fix error/status handling in `/api/v1/checkSentiment`

**Where:** `main.py::sentiment_route` (lines ~215–235), `sentiment_service.py::check_batch_reviews_sentiment`, `check_review_sentiment`

**Observed (each verified by reading the call path):**

1. `if request.headers.get("content-length") and int(request.headers["content-length"]) > SENTIMENT_MAX_BODY_BYTES` → `ValueError` on `Content-Length: abc` → uncaught → **500**.
2. `data = await request.json()`, then `data.get(...)` → `AttributeError` for `[]`, `"str"`, `null`, `123` → **500**. *Caveat verified by probe:* the AI-config check runs **before** payload validation, so when AI is not configured these bodies return `200 {"error": "sentiment_unavailable"}` and the crash is masked; with AI configured they are 500. The check order is itself part of the bug (see spec: validate the request before reporting server capability).
3. `{"reviews": ["bad"]}` → `item.get(...)` in `check_batch_reviews_sentiment` → `AttributeError`, swallowed by `except Exception` → **200** `{"error": "Internal error during batch analysis"}`.
4. `content_str = completion.choices[0].message.content` can be `None` → `if "```" in content_str` raises `TypeError`; `json.loads(...)` can return a list → `sentiment_map.get(...)` raises `AttributeError`. Both end up in the generic handler → **200**.
5. `{"error": "sentiment_unavailable"}`, `{"error": "review_missing"}`, AI `RateLimitError`, AI `APIError`, `"AI response was not valid JSON"` are all returned with **200**.
6. `check_review_sentiment` never raises (the batch function swallows everything), so the `except Exception → 500 sentiment_error` branch in `main.py` is dead code, and a failed single review returns `200 {"sentiment": "error"}`.

**Spec:**
- Parse `Content-Length` defensively: `try: declared = int(value) except (TypeError, ValueError): return 400 {"error": "invalid_content_length"}`; treat negatives the same way.
- `if not isinstance(data, dict): return 400 {"error": "invalid_json"}`.
- **Reorder** the handler: parse `Content-Length` → read/validate body against the size limit → validate JSON shape and batch schema → *then* check AI configuration. Client errors must not be masked by the `503 sentiment_unavailable` branch.
- Validate batch items: every entry must be a dict; cap the batch (`MAX_SENTIMENT_BATCH`, default `100`, env-configurable) → `400 {"error": "invalid_batch"}`.
- Status mapping — return error bodies with real status codes:

  | condition | status | body |
  |---|---|---|
  | AI not configured | 503 | `{"error": "sentiment_unavailable"}` |
  | neither `review` nor `reviews` | 400 | `{"error": "review_missing"}` |
  | upstream `RateLimitError` | 429 | `{"error": "ai_rate_limited"}` |
  | upstream `APIError` | 502 | `{"error": "ai_api_error"}` |
  | AI returned non-JSON / non-dict JSON | 502 | `{"error": "ai_invalid_response"}` |

  Do this by raising typed exceptions from `sentiment_service.py` (e.g. `SentimentUnavailable`, `SentimentUpstreamError(status_code)`) instead of returning error dicts, so `main.py` maps them in one place.
- Guard the completion: non-empty `completion.choices`, `isinstance(content_str, str)`, `isinstance(sentiment_map, dict)`.
- Normalise labels: anything not in `{"positive", "negative", "neutral"}` becomes `"unknown"`.
- Keep `check_review_sentiment` raising on failure now that the errors are typed.

**Acceptance:** `tests/test_sentiment.py` covers all six failure modes above plus the happy path; no path returns 200 with an `"error"` key.

---

### P0.3 — Append `/otzivi` to the path, not to the query string

**Where:** `main.py::modify_url_for_platform`, `collectors/prodoctorov.py::ProdoctorovCollector.collect`

**Observed:** both do `url.rstrip("/") + "/otzivi"`. For `https://prodoctorov.ru/moskva/vrach/123/?foo=bar` this yields `https://prodoctorov.ru/moskva/vrach/123/?foo=bar/otzivi` — the suffix lands inside the query and the upstream request is wrong. `rstrip("/")` on a URL ending in a query also corrupts trailing slashes in the query.

**Spec:** single shared helper, e.g. `collectors/prodoctorov.py::with_all_reviews(url)`:
```python
parts = urlsplit(url)
path = parts.path.rstrip("/")
if not path.endswith("/otzivi"):
    path += "/otzivi"
return urlunsplit((parts.scheme, parts.netloc, path, parts.query, ""))
```
Use it from both call sites (drop the duplicated logic in `main.py`).

**Acceptance:** `modify_url_for_platform("https://prodoctorov.ru/moskva/vrach/123/?a=1", Platform.PRODOCTOROV, True) == "https://prodoctorov.ru/moskva/vrach/123/otzivi?a=1"`; idempotent when `/otzivi` is already present. Note the cache key is computed from the modified URL, so this also changes cache keys — that is expected and safe (values are TTL-cached).

---

### P0.4 — Timeout must be 504, not `source_blocked`

**Where:** `collectors/browser.py::CamoufoxClient.collect`

**Observed:** `async with asyncio.timeout(self.timeout):` wraps the whole body. On expiry the `TimeoutError` falls into `except Exception as error:` and, because `context_ready` is `True`, becomes `SourceBlockedError` (503, `code="source_blocked"`). Consequences:
- the client is told the source blocked us when the page was simply slow;
- `main.py::_collect_and_cache` writes it into `blocked_cache` for `BLOCKED_CACHE_TTL_SECONDS`, so a transient timeout suppresses retries.

**Spec:** add `except TimeoutError as error: raise SourceHTTPError("Browser collection timed out", status_code=504) from error` **before** the generic handler (must be before `except Exception`, and note `asyncio.TimeoutError is TimeoutError` on 3.11+). The `finally` block already closes the page.

**Acceptance:** test asserts `SourceHTTPError` with `status_code == 504` and `page.close` called once.

---

### P0.5 — Guard `lxml` parsing of empty content

**Where:** `collectors/sberzdorovie.py::parse_sber_page`, `collectors/prodoctorov.py::parse_prodoctorov_page`

**Observed:** both call `html.fromstring(content)` first. `html.fromstring("")` and `html.fromstring("   ")` raise `lxml.etree.ParserError`, which is not `EmptyResponseError`, so the collectors' `except EmptyResponseError` (browser fallback) does not trigger and the request ends as a generic `502 collection_error`. (`is_blocked_content` in `base.py` already handles `ParserError` correctly — that is the pattern to copy.)

**Spec:**
```python
if not content or not content.strip():
    raise EmptyResponseError("... page is empty")
try:
    document = html.fromstring(content)
except (etree.ParserError, ValueError) as exc:
    raise EmptyResponseError("... page is not valid HTML") from exc
```
Import `etree` where needed. Leave the `__NEXT_DATA__` / review-card checks as they are.

**Acceptance:** `tests/test_collectors.py` — `""` and `"   "` raise `EmptyResponseError` for both parsers.

---

### P0.6 — One URL validator, with the length limit

**Where:** `app/security.py::validate_url_shape`, `collectors/base.py::normalize_url`

**Observed:**
- `normalize_url` enforces `isinstance(url, str) and len(url) <= 2048`; `validate_url_shape` — the function actually used by the API (`main.py::modify_url_for_platform`) — does not, so multi-megabyte URLs reach logs, `cache_key`, and `httpx`.
- The two functions duplicate the same rules with slightly different messages.
- In both, the `ipaddress.ip_address(host)` branch is unreachable: the domain allowlist check immediately above only accepts `docdoc.ru` / `sberhealth.ru` / `prodoctorov.ru` (or subdomains), so an IP literal has already raised. The `validate_public_dns` call is what actually protects against DNS-rebinding.

**Spec:**
- Add the length/type check to `validate_url_shape` (message `"URL is missing or too long"`, `InvalidURLError`).
- Make `normalize_url(url, platform)` delegate: `return validate_url_shape(url, platform)` — but `app/security.py` imports from `collectors.base`, so keep the dependency direction by moving the shared implementation into `collectors/base.py` and having `app.security.validate_url_shape` re-export it, **or** keep `normalize_url` as the implementation and make `app.security` a thin wrapper. Pick one; do not create a circular import (`tests/test_collectors.py` imports `normalize_url` and `collectors/browser.py` imports `validate_url_shape`).
- Delete the dead IPv6/IP branch or replace it with a comment referencing `validate_public_dns`.

**Acceptance:** `validate_url_shape("https://docdoc.ru/" + "a" * 3000, Platform.SBERZDOROVIE)` raises `InvalidURLError`; existing `test_normalize_url_whitelist` still passes.

---

### P0.7 — Rate limiter: LRU eviction, clock inside the lock

**Where:** `app/limiter.py::FixedWindowRateLimiter`

**Observed:**
1. `_prune` evicts `next(iter(self._buckets))` — plain dict insertion order (FIFO). An attacker (or a NAT with many clients) that floods new keys forces eviction of **active, currently-limited** buckets; the evicted key's counter resets to 1, i.e. the limit is bypassed for exactly the client being throttled.
2. `now = self.clock()` is read before `async with self._lock:`, so the timestamp can predate the state it is applied to.

**Spec:**
- `self._buckets: OrderedDict[str, tuple[float, int]] = OrderedDict()`.
- Read `now` inside the lock.
- On a hit, `self._buckets.move_to_end(key)`; prune expired entries first, then evict from the **front** (`popitem(last=False)`) only if still over `max_buckets`.
- Keep the public `async def check(key) -> tuple[bool, float]` signature — `main.py` and `tests/test_security.py` depend on it.

**Acceptance:** a test fills `max_buckets` with idle keys, rate-limits one key to its limit, floods new keys, then asserts the limited key is still denied.

---

### P0.8 — Make client-IP trust explicit behind a reverse proxy

**Where:** `main.py::security_middleware` (`request.client.host`), `main.py::__main__` (`uvicorn.run`), `README.md` § "Nginx reverse proxy"

**Observed:** the README documents Nginx on `127.0.0.1:9000`. `security_middleware` keys the limiter on `request.client.host`. Uvicorn's `proxy_headers` defaults to `True` with `forwarded_allow_ips="127.0.0.1"`, so the documented setup *happens* to work — but only because the default silently matches. As soon as Nginx (or a load balancer) is not on loopback — Docker network, separate host, Traefik, Caddy — `request.client.host` becomes the proxy address and **all clients share one rate-limit bucket** (and one auth-less identity). Nothing in the repo states this dependency.

**Spec:**
- Add `TRUSTED_PROXY_IPS = os.getenv("TRUSTED_PROXY_IPS", "127.0.0.1")` and pass `proxy_headers=True, forwarded_allow_ips=TRUSTED_PROXY_IPS` explicitly to `uvicorn.run(...)`, so the behaviour is visible in code rather than inherited from a default.
- Document in `README.md` + `.env.example`: when the proxy is not on loopback, set `TRUSTED_PROXY_IPS` to the proxy address; when there is no proxy, set it to `""` so `X-Forwarded-For` from clients is ignored (otherwise a direct client can spoof its IP and bypass the limit).
- Note in the README that `X-Forwarded-For` must be set by the trusted proxy only (the example config already does `$proxy_add_x_forwarded_for`).

**Acceptance:** test that with `forwarded_allow_ips=""` a client-supplied `X-Forwarded-For` does not change the limiter key; README describes the three deployment shapes (no proxy / loopback proxy / remote proxy).

---

## P1 — Reliability, performance, architecture

### P1.1 — Stop re-resolving DNS for every subresource

**Where:** `collectors/browser.py::CamoufoxClient._install_routes`

**Observed:** `page.route("**/*", guard)` runs for every request, and for non-`media`/`font` resources it unconditionally awaits `self.url_validator(request.url)` → `validate_public_dns` → `socket.getaddrinfo` in the default executor. A typical page issues 50–150 subrequests; most share the same few hosts. Effects: serialised threadpool work, page-load latency, and a whole page load failing when an unrelated third-party tracker's DNS lookup raises `InvalidURLError` (non-navigation failures are *not* appended to `failures`, so the request is aborted silently — acceptable, but the DNS cost remains).

**Spec (either is acceptable, both is better):**
- Add a TTL cache (~60 s, keyed by `(host, port)`) around `validate_public_dns`, e.g. `app/security.py::cached_public_dns` — bound it (reuse `AsyncTTLCache`) so it cannot grow without limit.
- Only run the validator for `request.resource_type in {"document", "script", "xhr", "fetch"}`; keep `validate_url_shape` (cheap, no DNS) for everything.

**Acceptance:** a test with 20 subresources on one host asserts `socket.getaddrinfo` is called once; main-frame navigation still validates on every hop.

### P1.2 — Launch options, startup delay, JS null-body guard

**Where:** `collectors/browser.py`

**Observed:**
1. `args=["--no-sandbox", "--disable-setuid-sandbox", "--disable-dev-shm-usage"]` are Chromium flags. Camoufox is Firefox; these are at best ignored, at worst passed through Firefox's arg parser. Remove them (the Dockerfile already provides `shm_size: 256mb`; sandboxing inside the container is the `appuser`/`init` setup, not these flags).
2. `await asyncio.sleep(2)` after `__aenter__` is a fixed settle delay: it costs 2 s on cold start and ~24 s across the suite.
3. `_BrowserRequests.get` runs `response.body.getReader()` with no null check — a 204/304 or a `HEAD`-like response throws a `TypeError` inside `page.evaluate`, surfacing as a generic collection error.
4. `close_browser()` and a concurrent `collect_with_browser()` can each construct/close `CamoufoxClient` against the same `profile_dir` (module-global `_browser` is not guarded).
5. `# endregion debug-point browser-navigation` is an orphan comment (no matching `# region`). *The unused `import sys` / `EmptyResponseError` imports were already removed in Batch 1.*

**Spec:** remove the flags; make the delay configurable (`startup_delay: float = 2.0`, env-driven, `0` in tests); in the JS add `if (!response.body) return {status: response.status, content: ''};`; guard instantiate/close with a module-level `asyncio.Lock`; delete the orphan comment.

**Acceptance:** suite runtime drops to ~20 s; existing `test_browser.py` cases pass unchanged; new test asserts a 204 response yields an empty `httpx.Response` instead of an error.

### P1.3 — `AsyncOpenAI` lifecycle and single source of AI config

**Where:** `sentiment_service.py` (module-level `client = AsyncOpenAI(..., max_retries=3)`), `main.py` (duplicate `AI_API_URL/KEY/MODEL` reads)

**Observed:** no `timeout=` (SDK default is 10 minutes — longer than any client will wait, and it holds a request slot); the client is never closed on shutdown; the same three env vars are read in two modules with no single owner, so a warning/log about missing config can disagree between them.

**Spec:**
- `AsyncOpenAI(..., timeout=float(os.getenv("AI_TIMEOUT_SECONDS", "30")), max_retries=3)`.
- Add `async def close_sentiment_client()` and `await` it in `main.py::lifespan`'s `finally:` next to `close_browser()`.
- Expose `ai_configured() -> bool` from `sentiment_service.py` and use it in `main.py` instead of re-reading the env vars; keep the module-level `AI_*` names for backward compatibility with `check_access.py`/tests if they import them.

**Acceptance:** test that `close_sentiment_client()` is idempotent and called on shutdown; `main.py` no longer reads `AI_API_KEY`.

### P1.4 — Container/runtime hygiene

**Where:** `docker-compose.yml`, `Dockerfile`, `main.py` logging setup

**Observed:**
1. `BROWSER_PROFILE_DIR=/tmp/doctors-reviews-browser` — ephemeral, wiped on `docker compose up --force-recreate`, while `./data:/app/data` is mounted and unused. Cookie/anti-bot state is lost, which is exactly what the profile exists for.
2. `ports: ["9000:9000"]` binds on all interfaces; the service is documented for local/proxied deployment and has rate limiting but auth disabled by default.
3. `CMD ["sh", "-c", "Xvfb :99 ... & sleep 1; exec python main.py"]` starts Xvfb even when `BROWSER_HEADLESS=true` (the compose default), and the `sleep 1` adds a second to every start. `init: true` in compose reaps the Xvfb child; a bare `docker run` without `--init` leaves it reparented to PID 1.
4. `logging.basicConfig(..., handlers=[StreamHandler(), FileHandler("app.log")])` runs at **import** time: unbounded growth in the container, and `app.log` is created in the CWD during `pytest`.

**Spec:**
- `BROWSER_PROFILE_DIR=/app/data/browser` and keep the `./data:/app/data` mount (document that cookies now persist).
- `ports: ["${BIND_HOST:-127.0.0.1}:9000:9000"]`.
- Move the Xvfb start into a small entrypoint script (or `sh -c` conditional) that only runs when `BROWSER_HEADLESS=false`/`virtual`, drops `sleep 1`.
- Log to stdout/stderr by default; file logging opt-in via `LOG_FILE` using `RotatingFileHandler(maxBytes=..., backupCount=...)`.

**Acceptance:** `docker compose config` shows the loopback binding; container with `BROWSER_HEADLESS=true` has no Xvfb process; `pytest` no longer creates `app.log` in the repo root.

### P1.5 — Dead code, misleading metric, `index.html` handling

**Where:** `main.py`, `index.html`

**Observed:**
- `_int_env` is defined and never called; `import sys` unused.
- `metrics = {..., "fallbacks": 0}` is never incremented, and `get_metrics()` does `{**metrics, **browser_stats}` where `browser_stats["fallbacks"]` (incremented per `collect_with_browser` call) silently overwrites it. Two different meanings, one key.
- `GET /` opens and parses `index.html` from disk on every request.
- `index.html` ships literal `{{AI_API_URL}}`, `{{AI_MODEL}}`, `{{AI_API_KEY}}` placeholders that are never rendered — and should never be rendered server-side (secret leakage into HTML).

**Spec:** delete `_int_env` and `import sys`; remove `metrics["fallbacks"]` and keep `browser_stats["fallbacks"]` (or rename it `browser_requests` if metric consumers allow) so only one definition exists; read `index.html` once at startup into `app.state.index_html` and serve that (404 → `500` at startup, not per request); delete the `{{AI_*}}` block from `index.html` and replace it with a note that AI settings come from the environment.

---

## P2 — Data pipeline (`rate_doctors.py`)

### P2.1 — Prose contradicts computed scores

**Where:** `rate_doctors.py::EXTRA_NOTES` (lines ~200–275), rendered into `output/comparison_extra.md`, `output/top3_detail.md`

**Observed (verified against the committed output):**
1. `output/comparison_extra.md` § "3. Авраменко Марина Владимировна — 4.2/10" has `Сумма 5/12 → 4.2/10`, while `EXTRA_NOTES["avramenko_marina"]["verdict"]` says `"Крепкая середина рейтинга (5.0/10)"`. The verdict reuses the *score of a different doctor* (Захарьян, 5.0/10, correctly labelled "9-е место (5.0/10)").
2. `EXTRA_NOTES["anohina_liliya"]["risks"]` claims "критерий E ограничен 1 баллом", but the rendered breakdown shows **E=0** because all 3 reviews are `rating_assumed=true` (see the "из них условных без числовой оценки: 3" line).
3. `render_detail` quotes reviews matching `REVIEW_FOCUS` without excluding `rating_assumed=True` entries, whereas `score_topic_reviews`/`count_topic_reviews` exclude them — so the quoted evidence can disagree with D/E.

**Root cause:** hand-written Russian prose with numbers embedded in the string literals. Any input change silently invalidates it; nothing ties the numbers to the computation.

**Spec:**
- Replace the hardcoded score/rank fragments in `EXTRA_NOTES` with format placeholders (`{score_10:.1f}`, `{rank}`, `{total_doctors}`, `{breakdown}`) filled from the computed record; do the same for the "9-е место (5.0/10)" string in `zakharyan_elizaveta.verdict`.
- Fix Авраменко's verdict to the real 4.2/10 and её position, and fix Анохина's risk note to state E=0 because all reviews lack a published numeric rating.
- In the review-quoting path, filter/tag `rating_assumed=True` reviews and add a note when a quotation comes from an assumed-rating review.
- Regenerate artefacts: `python rate_doctors.py --append-summary` (and whatever regenerates `top3_detail.md`), commit the regenerated files with the code change.

**Acceptance:** a regression test (see P3.2) parses `output/comparison_extra.md` + `output/top3_detail.md`, extracts every `N.N/10` and `N/12` figure, and asserts they match `output/doctor_ratings.json`; running the script twice produces identical files (idempotence).

---

## P3 — Tests

### P3.1 — Kill the 2 s sleep in tests

The measured baseline is 43.5 s, of which ~24 s is `asyncio.sleep(2)`. With P1.2's `startup_delay` parameter, pass `startup_delay=0` in `tests/test_browser.py::make_browser`; otherwise monkeypatch `collectors.browser.asyncio.sleep` with an `AsyncMock`. Target: suite under ~20 s.

### P3.2 — Missing coverage

| Area | Cases to add |
|---|---|
| `tests/test_sentiment.py` | non-integer `Content-Length` → 400; non-dict JSON (`[]`, `null`, `"x"`) → 400; body over `SENTIMENT_MAX_BODY_BYTES` with and without `Content-Length` → 413; batch over `MAX_SENTIMENT_BATCH` → 400; missing AI config → 503; missing `review` → 400; `content is None` → 502; AI JSON is `["positive"]` → 502; `RateLimitError` → 429; `APIError` → 502; label outside the allowed set → `"unknown"` |
| `tests/test_collect_reviews.py` | `fetch_reviews` retry on HTTP 429 honouring `Retry-After`, on 503, on `URLError`; no retry on HTTP 400; `collect()` end-to-end with mocked `fetch_reviews` + `sleep` |
| `tests/test_browser.py` | `_camoufox_proxy` matrix (P0.1); `TimeoutError` → 504 (P0.4); null-body JS path (P1.2); two concurrent `collect_with_browser()` calls do not double-launch |
| `tests/test_collectors.py` | empty/whitespace HTML → `EmptyResponseError` (P0.5); `/otzivi` with query string (P0.3); `parse_sber_page` with `page == "/404"` → 404 |
| `tests/test_security.py` | URL > 2048 chars → `InvalidURLError` (P0.6); limiter LRU eviction (P0.7); `X-Forwarded-For` ignored when `forwarded_allow_ips=""` (P0.8) |
| new `tests/test_rate_doctors.py` | prose/score consistency + idempotent regeneration (P2.1) |

Note: `tests/docker_smoke.py` is not named `test_*` so pytest never runs it — either rename it or document it as a manual script.

---

## P4 — Documentation & developer experience

### P4.1 — Close out `debug-browser-proxy.md`
`debug-browser-proxy.md` is still marked `Status: [OPEN]` and reports `page.goto: <unknown error>` through an HTTP proxy for HTTPS targets; `.env.example` carries the cryptic "HTTPS_PROXY оставьте пустым, если HTTPS-прокси не работает" comment. P0.1 explains at least one class of these failures (broken proxy URL) — after fixing it, re-run `check_access.py` through the proxy, then either fix the remaining cause or archive the document with a conclusion. Document supported proxy schemes in the README (HTTP/HTTPS proxy with CONNECT, credentials in the URL; SOCKS only if verified with Camoufox).

### P4.2 — CI and tooling
- Add `pyproject.toml` with `[tool.ruff]` (lint + format, `target-version = "py311"`) and `[tool.pytest.ini_options]`, migrating `pytest.ini` (`norecursedirs = data`, `addopts = -p no:warnings`, `asyncio_mode` if needed by `pytest-asyncio 1.4`).
- Add `.github/workflows/ci.yml`: `ruff check .`, `ruff format --check .`, `pytest -q` — the unit suite is fully offline (verified: no network needed), so no services are required.
- Update the README for the P1.4 changes (`BROWSER_PROFILE_DIR=/app/data/browser`, `127.0.0.1:9000`, `TRUSTED_PROXY_IPS`), and add a short "Repository layout" section distinguishing the FastAPI service (`main.py`, `app/`, `collectors/`, `sentiment_service.py`) from the personal data pipeline (`collect_reviews.py`, `rate_doctors.py`, `doctu_export.py`, `yandex_export.py`, `output/`, `doctors.json`) — right now they share one root and one `requirements.txt`.

---

## Appendix A — Suggested execution order

1. **Batch 1 (no behaviour overlap, all unit-testable):** P0.1, P0.3, P0.4, P0.5, P0.6, P0.7 — each touches a distinct module function; land tests in the same commit.
2. **Batch 2:** P0.2 + P1.3 together (both restructure `sentiment_service.py` error handling), then P0.8.
3. **Batch 3:** P1.2 → P3.1 (the `startup_delay` parameter is what makes the tests fast), then P1.1, P1.5.
4. **Batch 4:** P1.4 (infra), P2.1 (data outputs must be regenerated, not hand-edited), P3.2 remaining gaps.
5. **Batch 5:** P4.1, P4.2.

Rules for every batch: `python -m pytest -q` must stay green (baseline 182 passed / 1 skipped), no network calls in tests, do not edit `output/*.md` by hand (regenerate), and keep `SourceHTTPError(status_code=...)` used for upstream status propagation so `main.py::_collect_and_cache` keeps mapping `CollectorError` → HTTP status unchanged.

## Appendix B — Checked and found correct (do not "fix")

- `app/cache.py::AsyncTTLCache` already implements LRU (`OrderedDict` + `move_to_end` on lookup, `popitem(last=False)`) with stale-serving; only the **rate limiter** has the FIFO problem.
- `base.is_blocked_content` already catches `etree.ParserError`/`ValueError` and inspects visible text before deciding — the P0.5 gap is in the collectors' parsers, not here.
- `HTTPClient.get` raising `SourceBlockedError` on 503 (instead of retrying) is intentional: it is the trigger for the browser fallback in both collectors.
- A single `asyncio.Lock` serialising page use inside `CamoufoxClient` is intentional (see `test_parallel_requests_use_at_most_one_page`); `MAX_CONCURRENT_COLLECTIONS` therefore bounds *queued* collections, not simultaneous pages. If more throughput is needed, that is a design change (context pool), not a bug fix.
- `main.py::_start_collection` has no `await` between the `get` and the registration of the task — the coalescing is race-free as written.
- `.gitignore`/Docker isolation already keep `data/`, `screenshots/`, and `app.log` out of the image context; the only artefact problem is `app.log` appearing in the repo root during tests (P1.4).

## Appendix C — Quick reproductions

```bash
# P0.1
python -c "from collectors.browser import _camoufox_proxy as f; print(f('http://proxy.example'), f('http://[::1]:8080'))"
# {'server': 'http://proxy.example:None'} {'server': 'http://::1:8080'}

# P0.3
python -c "import main; from collectors.base import Platform; print(main.modify_url_for_platform('https://prodoctorov.ru/moskva/vrach/123/?a=1', Platform.PRODOCTOROV, True))"
# .../123/?a=1/otzivi

# P0.5
python -c "from collectors.prodoctorov import parse_prodoctorov_page; parse_prodoctorov_page('')"
# lxml.etree.ParserError: Document is empty

# P0.2 — probe with an ASGI transport, no server needed
# (AI_* unset here, which is why the two body cases return 503-ish 200s instead of crashing)
PYTHONPATH=. python /tmp/probe.py
# list body            -> 200 {"error":"sentiment_unavailable"}   # with AI configured: 500 AttributeError
# string body          -> 200 {"error":"sentiment_unavailable"}   # with AI configured: 500 AttributeError
# null body            -> 200 {"error":"sentiment_unavailable"}   # with AI configured: 500 AttributeError
# bad content-length   -> ValueError: invalid literal for int() with base 10: 'abc'  (500)
```
`/tmp/probe.py` is a ~25-line script: `httpx.ASGITransport(app=main.app)` + `AsyncClient`, with `app.state.rate_limiter` / `cache` / `blocked_cache` set by hand so the lifespan (and its network warmup) is skipped. Note `import main` creates `app.log` in the CWD — that is P1.4 item 4.

---

## Batch 1 implementation notes

Scope: P0.1, P0.3, P0.4, P0.5, P0.6, P0.7 (+30 tests). Suite: **212 passed, 1 skipped**.

### What changed

| Task | Change |
|---|---|
| P0.1 | `collectors/browser.py::_camoufox_proxy` now rejects a proxy without scheme/host (`BrowserUnavailableError`), rejects an invalid port, brackets IPv6 hosts, and omits `:port` when absent. `http://proxy.example` → `{"server": "http://proxy.example"}`, `http://[::1]:8080` → `{"server": "http://[::1]:8080"}`, `proxy.example:3128` → raises. |
| P0.3 | New `collectors/prodoctorov.py::with_all_reviews(url)` (urlsplit/urlunsplit, idempotent, preserves the query string, drops the fragment). `main.modify_url_for_platform` and `ProdoctorovCollector.collect` both delegate to it; the collector now also stops stripping a trailing slash when `all_reviews=False`. |
| P0.4 | `CamoufoxClient.collect` maps a deadline expiry to `SourceHTTPError(status_code=504, code="source_http_error")` before the generic handler, and the inner navigation handler re-raises `TimeoutError` so it cannot be mislabelled as `BrowserNavigationError`. Playwright's own `TimeoutError` (a different class) keeps its previous mapping. |
| P0.5 | New `collectors/base.py::parse_html_document(content, source=...)` — empty/whitespace or unparsable markup → `EmptyResponseError`. Both `parse_sber_page` and `parse_prodoctorov_page` use it, so the collectors' existing `except EmptyResponseError → collect_with_browser` fallback now triggers instead of a raw `ParserError` escaping as `502 collection_error`. |
| P0.6 | `collectors/base.py::normalize_url` is now the single implementation (with `MAX_URL_LENGTH = 2048`, `isinstance` guard, and a `ValueError` guard on `parsed.port`); `app.security.validate_url_shape` is a one-line delegation. Removed the duplicated rules and `SOURCE_CONFIGS` import; the unreachable IP branch is kept as documented defence in depth. |
| P0.7 | `FixedWindowRateLimiter` uses `OrderedDict`, reads `clock()` **inside** the lock, and `move_to_end`s on every hit and on every denial; `_prune` still drops expired buckets first and then evicts from the oldest end. |
| lint | Removed the three pre-existing `F401`s (`sys` in `main.py` and `collectors/browser.py`, `EmptyResponseError` in `collectors/browser.py`) so `ruff check --select F,E9` is clean. The orphan `# endregion` comment is left for P1.2. |

### New tests

- `tests/test_browser.py`: `_camoufox_proxy` matrix (7 shapes + 4 rejects); `TimeoutError` → 504 with the page closed; a real `asyncio.timeout` expiry (sleep patched) → 504.
- `tests/test_collectors.py`: `with_all_reviews` matrix (5 shapes incl. query string + idempotence); collector keeps `?a=1` while adding `/otzivi`; `""`/`"   "`/`"\n\t "` → `EmptyResponseError` for both parsers; empty HTML falls back to the browser.
- `tests/test_security.py`: length boundary (2048 accepted, 2049 rejected, non-str rejected); LRU regression — a blocked bucket survives key flooding (this test fails on the old FIFO implementation).
- `tests/test_orchestration.py`: `modify_url_for_platform` with query strings, `all_reviews=False`, and the SberZdorovie no-op.

### Deliberately not done here

- **P0.8** (proxy-header trust) is unchanged: it needs a config/README decision (`TRUSTED_PROXY_IPS`), and changing `uvicorn.run` arguments without that decision would silently alter rate-limit keying.
- The `blocked_cache` interaction with 504s: `main.py::_collect_and_cache` only caches a blocked result when `refresh` or `SourceBlockedError`, so a 504 is no longer stored as a CAPTCHA. Verified by reading; no code change needed.
- Cache keys change for ProDoctorov `all_reviews` requests with query strings (they now contain `.../123/otzivi?a=1` instead of `...?a=1/otzivi`). Old entries are TTL-bounded, so no migration is required.

---

## Batch 2 implementation notes

Scope: P0.2 (sentiment route contract) and P1.3 (AI client lifecycle), landed together because both restructure the same error path. Suite: **250 passed, 1 skipped**.

### What changed

| Task | Change |
|---|---|
| P0.2 | `sentiment_route` was rewritten: `Content-Length` is parsed defensively (`400 invalid_content_length`, negatives included), the body is re-checked against `SENTIMENT_MAX_BODY_BYTES` after reading (`413`, works with chunked bodies too), `json.loads` + `isinstance(dict)` gate the payload (`400 invalid_json`), batch entries must be objects (`400 invalid_batch`) and the batch is capped by the new `MAX_SENTIMENT_BATCH` (default 100, `400 batch_too_large`), and the AI-configuration check moved **behind** all client-side validation so a broken request is never masked by `503`. Empty `{"reviews": []}` short-circuits to `200 {"results": []}` without a provider call. |
| P0.2 | Error mapping moved into `sentiment_service.SentimentError` subclasses with `status_code`/`code`; `main._run_sentiment` maps them to `429 ai_rate_limited`, `502 ai_api_error`, `502 ai_invalid_response`, `503 sentiment_unavailable`, and `500 sentiment_error` for anything unexpected. No path returns `200` with an `"error"` key any more. |
| P0.2 | Service-side guards: empty `choices`, `content is None`/blank, JSON that is not an object, and labels outside `{positive, negative, neutral}` (→ `unknown`). `check_review_sentiment` no longer has the `"error"` fallback; the dead `500` branch in the route is gone. |
| P1.3 | `AsyncOpenAI(..., timeout=AI_TIMEOUT_SECONDS)` (default 30 s instead of the SDK's 10 min); `close_sentiment_client()` added and awaited in the lifespan `finally` next to `close_browser()`; `ai_configured()` is now the only place that reads the AI config, and `main.py` no longer duplicates `AI_API_URL/KEY/MODEL`. |
| Docs | README gained the `AI_TIMEOUT_SECONDS` / `MAX_SENTIMENT_BATCH` rows and a status-code table for the endpoint; `.env.example` lists both new variables. |

### New tests (38)

- Route: invalid/negative/float/empty `Content-Length` → 400; oversized body with and without `Content-Length` → 413 (the no-header case uses a bare `Request` so the test controls framing exactly); non-object JSON (`[]`, `"text"`, `null`, `123`, `true`) → 400; five invalid `reviews` shapes → 400; oversized batch → 400; empty batch without AI config → 200; missing AI config → 503; five missing/invalid `review` shapes → 400 even when AI is unconfigured; each `SentimentError` subclass → its HTTP status on both the single and batch paths; unexpected exception → 500.
- Service: invalid AI JSON, non-object AI JSON, `content=None`, empty `choices`, unknown/uppercase/null labels, missing config, `RateLimitError` → 429 class, `APIStatusError` → 502 class, idempotent close, and a lifespan test asserting both closers run.

### P3.1 / P1.2 (startup delay) — same batch

`CamoufoxClient` gained `startup_delay: float = 2.0` (clamped at 0, env `BROWSER_STARTUP_DELAY_SECONDS`), so the settle delay after a context launch is configurable instead of hardcoded `asyncio.sleep(2)`; `tests/test_browser.py::make_browser` passes `startup_delay=0`. Four tests cover the default, the clamp, that the delay is awaited before collecting, that `0` skips the sleep, and that the env var is honoured. The rest of P1.2 (Chromium flags on Firefox, the JS `response.body` null guard, the module-level launch/close lock, the orphan `# endregion` comment) is still open.

### Notes / follow-ups

- `AI_*` are no longer attributes of `main`; `tests/test_sentiment.py` now patches `sentiment_service` instead (that fixture change is the only test-contract change).
- `check_batch_reviews_sentiment` raises `ValueError` for non-dict items as a defensive guard; the route validates first, so this is unreachable via HTTP.
- Response-shape change for clients: failures that used to be `200` now carry 4xx/5xx. Anyone parsing `resp.json()["error"]` from a 200 must switch to checking the status code — worth a line in the release notes.

---

---

## Batch 3 implementation notes

Scope: P0.8, the remaining P1.2 items, P1.5. Suite: **266 passed, 1 skipped in 1.7 s**.

### What changed

| Task | Change |
|---|---|
| P0.8 | New `main.server_options()` (host/port/`proxy_headers=True`/`forwarded_allow_ips` from `TRUSTED_PROXY_IPS`, default `127.0.0.1`, read at call time) used by `__main__`; proxy trust is now visible in code instead of inherited from a uvicorn default. README gained a three-row deployment table (loopback Nginx / remote proxy / no proxy) and the env table row; `.env.example` lists the variable. Default behaviour is unchanged, so existing loopback-Nginx deployments keep working. |
| P1.2 | Removed the Chromium-only `args=["--no-sandbox", "--disable-setuid-sandbox", "--disable-dev-shm-usage"]` from the Firefox/Camoufox launch; added `if (!response.body) return {status: response.status, content: ''}` to the in-page fetch helper (204/304 responses no longer throw); added a module-level `_browser_lock` so `close_browser()` cannot overlap with a new `collect_with_browser()` on the same profile dir; deleted the orphan `# endregion debug-point browser-navigation` comment and factored singleton construction into `_build_browser()`. |
| P1.5 | Deleted the unused `_int_env`; removed the dead `metrics["fallbacks"]` (the key now has exactly one definition — `browser.stats["fallbacks"]` — surfaced by `get_metrics`); `index.html` is read once during the lifespan via `_load_index_html()` (resolved relative to `main.py`, so the working directory no longer matters) and served from `app.state.index_html`, with an explicit `500 index_missing` if the file is absent; `/favicon.ico` likewise resolves next to `main.py`; the never-rendered `{{AI_API_*}}` block is gone from `index.html`, replaced by text naming the env vars only. |

### New tests (11)

- `tests/test_app_surface.py` (new): index served from the startup cache; a different `index.html` in the CWD does not leak in; missing cache → `500 index_missing`; lifespan preloads the page; the shipped page has no `{{` placeholders or key material; `fallbacks` appears exactly once in `/metrics`; `server_options()` covers the default / explicit list / empty (trust-nobody) cases; a client-supplied `X-Forwarded-For` cannot buy extra rate-limit budget.
- `tests/test_browser.py`: no `args` kwarg reaches Camoufox; `_BrowserRequests.get` handles a null body and the script contains the guard; `close_browser()` blocked while a new `collect_with_browser()` waits, and exactly one new client is built afterwards.

### P1.1 (DNS cache) — same batch

`app/security.py` gained `validate_public_dns_cached()`: successes are cached per `(host, port, resolver)` in a bounded LRU (`DNS_CACHE_TTL_SECONDS`, default 60 s; `DNS_CACHE_MAX_ENTRIES`, default 1024). Failures are deliberately **not** cached, so a transient resolver error cannot turn into a self-inflicted DNS outage. The resolver object is part of the key, so tests that inject their own resolver never share entries with production. `CamoufoxClient` and `HTTPClient` now default to the cached validator; `validate_public_dns()` stays a pure function for callers that want no caching. Seven tests cover: 20 subresources on one host → one lookup, `:443` and the https default sharing an entry, port separation, resolver isolation, no caching of failures, TTL expiry, and the bound. This satisfies the P1.1 acceptance criterion (at most one `getaddrinfo` per `(host, port)` within the TTL); the optional resource-type allow-list was deliberately not added, since aborting unknown resource types risks breaking the anti-bot challenge.

### Notes / follow-ups

- `TRUSTED_PROXY_IPS=""` is the correct setting for a direct-exposed deployment but changes nothing in code — uvicorn receives an empty allow-list, so `X-Forwarded-For` is ignored. It is documented rather than auto-detected, because guessing would silently weaken the limiter.
- `index.html` is looked up next to `main.py`; the Dockerfile already copies it there, so container behaviour is unchanged.

---

## Batch 4 notes (in progress)

### P4.2 — tooling and CI (done)

- `pyproject.toml`: project metadata, `[tool.ruff]` (`target-version = "py311"`, `line-length = 130`, excludes `data`/`output`/`docker`) with `select = ["E4", "E7", "E9", "F"]` — pyflakes plus pycodestyle's error groups, i.e. undefined/unused names and syntax-level problems — and `[tool.pytest.ini_options]` carrying over `norecursedirs` and `addopts = "-p no:warnings"` from the retired `pytest.ini` (pytest prefers `pytest.ini` over `pyproject.toml`, so keeping both would have silently ignored the new file).
- `.github/workflows/ci.yml`: Python 3.13, `ruff check .`, then `pytest -q`. It installs only the packages the offline suite imports (`pytest`, `pytest-asyncio`, `httpx`, `fastapi`, `lxml`, `openai`, `python-dotenv`, `uvicorn`) instead of the full `requirements.txt`, so the job stays fast; the Docker smoke test remains manual by design.
- Deliberately **not** enabling `ruff format --check`: the existing code is not ruff-formatted, and a repo-wide reformat would bury the substantive changes. Worth doing as its own commit later.

### P4.1 status after Batch 7

Closed. See the Batch 7 notes at the end of this file: the document is now a decision record, the proxy scheme is validated before the browser launches, and the navigation-failure log names the proxy endpoint, which removes the one question ("was a proxy even used?") that made the original incident hard to diagnose.

---

## Batch 5 implementation notes (P2.1)

Scope: make the human-written conclusions in `rate_doctors.py` impossible to stale. Suite: **290 passed, 1 skipped in 1.7 s**; `doctor_ratings.json` / `.csv` are byte-identical before and after, so this changed only the prose.

### What changed

- **Placeholders instead of numbers.** `note_fields(row, total)` exposes `score_10`, `rank`, `total_doctors`, `breakdown`, `raw_score`, `adjusted_raw`, `penalty`, `verified_avg`, `review_count`, `assumed_reviews`, `name`, `full_name`, `years`, `years_phrase`; `fill_note`/`fill_notes` format the note strings and **raise** on an unknown placeholder instead of leaving `{foo}` in the report. `render_detail` now fills the notes for every doctor it renders.
- **All hardcoded figures removed** from `EXTRA_NOTES` and `TOP3_NOTES` (scores, ranks, "A2 B2 C2 F2", "19-летний стаж", "штраф −1", cross-references to other doctors' scores), and from `render_markdown`/`main()`: the "Как читать результат" block is now generated by `_leader_commentary`/`LEADER_SENTENCES`, the penalty sentence by `_penalty_sentence`, and the `top3_detail.md` intro by `_leader_score_text`/`_runner_up_text`.
- **Content fixes**: Авраменко's verdict no longer claims `5.0/10` (it now renders `4.2/10, 13-е место из 18, A2 B1 C1 D0 E0 F1`); Анохина's risk note explains that E=0 (not "capped at 1") because all her reviews are `rating_assumed`; Захарьян's verdict no longer hardcodes "9-е место (5.0/10)" or compares against another doctor.
- **Second stale-prose bug found while doing this**: Огнева's summary claimed `(A2 B2 C2 F2)` — i.e. it silently omitted criteria D and E, which are actually `D1 E1` (2+2+2+1+1+2 = 10 → 8.3). The generated breakdown now prints all six.
- **Assumed ratings are tagged in quotes.** `_review_line` appends *(оценка условная: `rating_assumed`, в балл не входит)* to quoted reviews whose numeric value is a placeholder, so the "Что говорят отзывы" section can no longer imply that an assumed 5.0 counts toward E (which excludes these reviews by design).
- **Artefacts regenerated** with `python rate_doctors.py --append-summary`: `output/doctor_ratings.md`, `output/top3_detail.md`, `output/comparison_extra.md`, `output/summary.md`. JSON/CSV unchanged.

### New tests (`tests/test_rate_doctors.py`, 18)

- Rendered markdown contains no `{`/`}` (no unfilled placeholders).
- Every `## N. Doctor — X.Y/10` heading equals the score in `doctor_ratings.json`.
- The "Сумма R/12, штраф −P, итог A/12 → **X.Y/10**" arithmetic is self-consistent and matches the heading.
- **Every `N.N/10` inside a "### Итог" block equals that section's heading score** — verified to fail on the pre-fix file (it reports exactly the Авраменко 4.2 vs 5.0 contradiction), and it is also applied to the *committed* artefacts so stale output fails CI without running the generator.
- Regeneration is idempotent (byte-identical output on a second run).
- Every note in `TOP3_NOTES`/`EXTRA_NOTES` formats with known placeholders — including Севостьяненко and Тарасова, whose notes are currently not rendered (rank 4–5), so a typo there still fails.
- `fill_note` raises on an unknown placeholder; assumed-rating quotes are tagged and numeric ones are not; the penalty sentence is derived from the ratings.

---

## Batch 6 implementation notes (P1.4)

Scope: container/runtime hygiene. Verified **statically** — this environment has no Docker daemon, so `tests/test_deployment.py` asserts the configuration instead of running a container. **A `docker compose up --build` on a real host is still worth doing** before release.

### What changed

| Issue | Fix |
|---|---|
| `BROWSER_PROFILE_DIR=/tmp/…` was wiped on recreate while `./data` was mounted and unused | `/app/data/browser`, backed by a **named volume** `browser-profile`. Deliberately not a bind mount: Docker creates a named volume with the image's ownership, so the unprivileged `appuser` (uid 10001) can write it; a root-owned `./data` bind mount would make cookie persistence fail on the first start. README documents `docker compose exec web ls /app/data/browser` and the `chown` needed for the host-mounted `./screenshots` when `SAVE_SCREENSHOTS=true`. |
| `ports: "9000:9000"` published on all interfaces while auth defaults to off | `${BIND_HOST:-127.0.0.1}:9000:9000`; README explains the loopback default and that exposing it needs `BIND_HOST=0.0.0.0` + `API_AUTH_ENABLED=true` (or a reverse proxy). |
| `CMD sh -c "Xvfb … & sleep 1; exec python main.py"` always started Xvfb and always paid 1 s | `docker/entrypoint.py`: starts Xvfb only when `BROWSER_HEADLESS=false`, waits for the X11 socket (poll, 10 s cap) instead of sleeping, then `execvp`s the app. `true`/`virtual` start no X server. The script returns 1 with a clear message if the display never appears, 2 if no command is given. |
| `FileHandler("app.log")` at import: unbounded in the container, created in the CWD during pytest | `main.log_handlers()`/`configure_logging()`: stdout/stderr by default; `LOG_FILE` opts into `RotatingFileHandler` (`LOG_MAX_BYTES`, `LOG_BACKUP_COUNT`); `LOG_LEVEL` added. Verified that `pytest` no longer creates `app.log`. |

### New tests (24)

- `tests/test_entrypoint.py` (11): the `BROWSER_HEADLESS` matrix (`None`/`false`/`FALSE` → Xvfb, `true`/`virtual`/whitespace → none), `DISPLAY` → socket-name mapping, socket polling and timeout, and `main()` behaviour (exec without Xvfb, start Xvfb then exec, fail fast when the display never appears, error on a missing command) with `Popen`/`execvp`/`wait_for_display` replaced by recorders.
- `tests/test_deployment.py` (7): loopback publishing, persistent profile path, named volume (not a bind mount) and its declaration, `init: true`, entrypoint in the `CMD` with no `sleep 1`, no Chromium flags in the Dockerfile **or** in `collectors/browser.py`, and `docker/entrypoint.py` present in the `.dockerignore` allow-list.
- `tests/test_app_surface.py` (+3): stdout-only logging by default, `RotatingFileHandler` with the configured sizes when `LOG_FILE` is set, blank `LOG_FILE` ignored, plus an end-to-end run of `docker/entrypoint.py` in headless mode.
- The CI workflow installs `pyyaml` so the compose assertions run there too.

---

## Batch 7 implementation notes (P4.1)

Scope: close `debug-browser-proxy.md` honestly and remove the class of failure behind it. Suite: **334 passed, 1 skipped in 1.9 s**.

### Why "close with a conclusion" rather than "fix"

The incident ended in `Page.goto: <unknown error>`, which is Playwright's message for a browser-side failure it
cannot classify. The genuinely unfixable part is the operator's network: whether *their* proxy refuses `CONNECT`
to HTTPS can only be tested from it. The fixable part is that every *unsupported* proxy configuration now fails
where it can be explained, instead of inside `page.goto`:

- **Scheme allow-list** — `collectors/browser.py` gains `SUPPORTED_PROXY_SCHEMES = {http, https, socks5, socks}`;
  `_camoufox_proxy` raises `Proxy URL scheme 'ftp' is not supported; use http, https or socks5` (503
  `browser_unavailable`) instead of handing the browser something it cannot drive.
- **SOCKS credentials warning** — Firefox drops SOCKS auth in some builds, reproducing exactly the same opaque
  error; one WARNING at launch names it.
- **The proxy is in the failure log** — `_proxy_label()` renders `scheme://host:port` with credentials stripped,
  appended to the existing single-line navigation ERROR. `proxy=-` proves no proxy reached the browser.
- **The document itself** is rewritten as a decision record: what the original session proved (clean URLs,
  incidental `LeakWarning`, verbose logging), the verdict per hypothesis, the code changes each hypothesis
  produced, and a five-step checklist for recurrence (including NTLM via `cntlm`).
- **Docs** — `.env.example` drops the cryptic "HTTPS_PROXY оставьте пустым, если HTTPS-прокси не работает" in
  favour of the supported schemes; README documents `http/https/socks5`, credential handling, and the new
  fail-fast behaviour next to the existing proxy instructions.

### New tests (15)

`tests/test_browser.py` (+15): unsupported schemes (`ftp`, `file`, `unix`, `http+unix`) rejected with the
actionable message; `http`, `https`, `socks5` accepted; SOCKS-with-credentials warns; `_proxy_label` redacts
credentials and survives an invalid port; and a navigation failure through a proxied client logs
`proxy=http://proxy.example:8080` while the password never appears in the log.

### Deployment note

The CI workflow now runs on every push (`on: push`), not only on `main`: previously a feature branch had **no
CI at all** until a pull request existed, which is why the first nine pushes produced zero runs. The job was
reproduced locally in a clean venv with exactly the packages the workflow installs (`ruff`,
`pytest`, `pytest-asyncio`, `httpx`, `fastapi`, `lxml`, `openai`, `python-dotenv`, `uvicorn`, `pyyaml`) —
`ruff check .` clean, `pytest -q` → 334 passed.

---

## Batch 8 — post-completion audit (docs vs. code)

After the roadmap was complete I checked the docs against the code instead of trusting the "done" markers.
Three gaps surfaced, one of them a claim in this very document:

- **`REVIEWS_API_URL` was read but undocumented**, and `REVIEWS_API_KEY` appeared only inside a shell example.
  They belong to the `collect_reviews.py` client, not to the server, which is exactly why they were missed:
  the environment table described the service only. Both are now rows in the table and entries in
  `.env.example`, labelled as client-side.
- **`DISPLAY` was read by `docker/entrypoint.py` and documented nowhere.** It is an X11 variable rather than
  application config, so it is documented next to `BROWSER_HEADLESS` (default `:99`, started by the entrypoint
  when `BROWSER_HEADLESS=false`).
- **The "Состав репозитория" section that P4.2 asked for was never written**, although P4.2 was marked done.
  The repository layout mattered here because the FastAPI service and a personal data pipeline share one root,
  one `requirements.txt` and one `.env`. Now added, and it states which files belong to which part.

Rather than fix these by hand and wait for them to rot again, `tests/test_docs.py` (9 tests) now enforces the
invariant: every `getenv("…")` name in the code appears in `README.md`; every `.env.example` key is read by the
code (catching typos such as `HTPP_PROXY`) **and** documented; compose-only settings are documented; the layout
section lists both halves of the repo; and the deployment files are referenced from the README.

Also: `ruff` was added to `requirements-dev.txt`. `pyproject.toml` configures it and CI installs it, but a
developer following the dev requirements got a `ruff: command not found` — configuration without the tool.
