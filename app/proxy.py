"""Proxy configuration shared by HTTP and browser clients."""
import os
from urllib.parse import urlsplit

SUPPORTED_PROXY_SCHEMES = {"http", "https", "socks5", "socks"}


def resolve_proxy(proxy: str | None) -> str | None:
    if proxy is not None:
        return proxy.strip() or None
    return next((value.strip() for key in ("HTTPS_PROXY", "HTTP_PROXY")
                 if (value := os.getenv(key, "")).strip()), None)


def proxy_label(proxy: str | None) -> str:
    if not proxy:
        return "none"
    try:
        parsed = urlsplit(proxy)
        host = parsed.hostname
        port = parsed.port
        if not host or parsed.scheme not in SUPPORTED_PROXY_SCHEMES:
            return "invalid"
        host = f"[{host}]" if ":" in host else host
        return f"{parsed.scheme}://{host}" + (f":{port}" if port is not None else "")
    except ValueError:
        return "invalid"
