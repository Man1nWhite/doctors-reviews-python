# Decision record: browser proxy navigation failure

Status: **CLOSED** (2026-12-03) — cause class identified, diagnostics added, recurrence procedure below.
Previously: `[OPEN]`.

## Original symptom

Camoufox/Playwright failed during `page.goto` with `Page.goto: <unknown error>` when an HTTP proxy was
configured for HTTPS pages. The console also showed a full traceback and a Camoufox `LeakWarning`.

## What the original session established

- `check_access.py` reproduced the navigation failure for both sources.
- The runtime URLs contained no stray characters:
  `https://ekb.docdoc.ru/doctor/Brant_Ekaterina`, `https://prodoctorov.ru/volgograd/vrach/1380841-nazarov`.
- Camoufox started successfully *with* the proxy; the failure happened later, in `page.goto`.
- The `LeakWarning` was emitted before navigation and recommended `geoip=True`.

## Resolution of each hypothesis

| # | Hypothesis | Verdict |
|---|---|---|
| 1 | A literal backtick/format char leaked into the URL | **Disproved** — logged URLs are clean. |
| 2 | The proxy cannot CONNECT to HTTPS through Camoufox | **Partly confirmed, partly unfixable here.** The *parseable* failure modes are now caught before the browser starts (see below). Whether the operator's specific proxy refuses `CONNECT` can only be tested from that network. |
| 3 | Navigation errors are logged too verbosely | **Fixed** — one ERROR line per failure, traceback demoted to DEBUG. |
| 4 | `LeakWarning` is incidental | **Confirmed** — `geoip=bool(proxy)` is now passed, which is what the warning asked for. |

## What was changed as a result

`Opaque "Page.goto: <unknown error>"` was the real cost of this incident: it appeared hours away from its
cause. The cause class is "the proxy URL never described a proxy the browser can use", so every such case
now fails immediately with an actionable 503 `browser_unavailable` instead of a navigation error:

- **P0.1** — `_camoufox_proxy` rejects a URL without scheme/host and a non-numeric port, splits credentials
  out of the server string (Playwright rejects `user:pass@` inside `server`), unquotes them, and restores
  IPv6 brackets.
- **Proxy scheme allow-list** — `SUPPORTED_PROXY_SCHEMES = {http, https, socks5, socks}`. `ftp://`,
  `file://`, `http+unix://` and typos now raise
  `Proxy URL scheme 'ftp' is not supported; use http, https or socks5` at startup.
- **SOCKS with credentials warns** — Firefox silently drops SOCKS authentication in some builds, which
  reproduces the same "unknown error" far from the cause; one WARNING at launch points at it.
- **The proxy endpoint is now in the failure log** — `_proxy_label` prints `scheme://host:port` (never
  credentials) on every navigation failure:
  `Browser navigation failed platform=… error_type=RuntimeError reason=… proxy=http://proxy.example:8080`.
  `proxy=-` proves the browser was *not* given a proxy, which removes the first question of any repeat
  investigation.

## If it recurs

The original network is not available from CI, so the remaining statement "the corporate proxy refuses
CONNECT" is not verified. Should `Page.goto: <unknown error>` come back:

1. Confirm the proxy itself can tunnel HTTPS, independently of the browser:
   `curl -x http://proxy-host:8080 -pI https://prodoctorov.ru/` — a 405/200 here means CONNECT works.
2. Check the scheme: `HTTPS_PROXY` must be `http://`, `https://` or `socks5://`.
3. Run `python check_access.py`; the navigation ERROR line now ends with `proxy=…`. `proxy=-` means the
   environment variable did not reach the process (a classic Docker/`.env` mistake).
4. Reproduce with the browser only, bypassing the API: `BROWSER_HEADLESS=true python check_access.py`.
5. If the proxy authenticates via NTLM/Kerberos, an HTTP proxy URL with basic credentials is not enough —
   put a local unauthenticated proxy (e.g. `cntlm`) in front and point `HTTPS_PROXY` at it.

## Why this is closed rather than fixed-and-forgotten

The document reported an unresolved `[OPEN]` state with no owner and no next step, which is worse than no
document. Every actionable finding is now either code (`collectors/browser.py`), a test
(`tests/test_browser.py`: scheme rejection, credential redaction, proxy in the failure log), or the
checklist above. There is no remaining question that can be answered without the original proxy.
