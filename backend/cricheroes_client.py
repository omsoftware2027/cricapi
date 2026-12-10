"""HTTP client for the CricHeroes private JSON API.

Uses the same headers as the scorecard scraper. When Bright Data proxy
credentials are configured, requests go through that residential proxy —
the path production needs, because CricHeroes is behind Cloudflare.
Without credentials the call goes direct, which works from networks
Cloudflare does not challenge.
"""
from __future__ import annotations

from typing import Optional
from urllib.parse import urlencode

import requests

from config import (
    brightdata_proxy_url,
    CRICHEROES_API_BASE,
    CRICHEROES_API_KEY,
    CRICHEROES_UDID,
    CRICHEROES_UA,
)

# InsecureRequestWarning fires on every proxied call (verify=False, same as
# the scorecard scraper). A match center refresh would otherwise log one
# warning per request.
try:
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except Exception:
    pass


class CricHeroesError(Exception):
    def __init__(self, message: str, *, cloudflare: bool = False, status_code: int = 422):
        super().__init__(message)
        self.cloudflare = cloudflare
        self.status_code = status_code


def _headers() -> dict:
    return {
        "User-Agent": CRICHEROES_UA,
        "Accept": "application/json, text/plain, */*",
        "Origin": "https://cricheroes.com",
        "Referer": "https://cricheroes.com/",
        "api-key": CRICHEROES_API_KEY,
        "udid": CRICHEROES_UDID,
        "device-type": "Chrome: 128.0.0.0",
    }


def cricheroes_get(
    path: str,
    params: Optional[dict] = None,
    *,
    require_proxy: bool = False,
    timeout: Optional[int] = None,
) -> dict:
    """GET a CricHeroes JSON endpoint. `path` is under /api/v1, e.g. '/tournament/get-tournament-detail/1'."""
    proxy = brightdata_proxy_url()
    if require_proxy and not proxy:
        raise CricHeroesError(
            "CricHeroes is Cloudflare-protected. A Bright Data residential proxy is required. "
            "Please configure BRIGHTDATA_PROXY_USER and BRIGHTDATA_PROXY_PASS on the server.",
            cloudflare=True,
        )

    if path.startswith("http://") or path.startswith("https://"):
        url = path
    else:
        if not path.startswith("/"):
            path = "/" + path
        url = f"{CRICHEROES_API_BASE}{path}"
    if params:
        clean = {k: v for k, v in params.items() if v is not None}
        if clean:
            url = f"{url}?{urlencode(clean)}"

    proxies = {"http": proxy, "https": proxy} if proxy else None
    try:
        response = requests.get(
            url,
            headers=_headers(),
            proxies=proxies,
            verify=False if proxy else True,
            timeout=timeout if timeout is not None else (90 if proxy else 30),
        )
    except Exception as e:
        raise CricHeroesError(f"Failed to reach CricHeroes: {e}") from e

    body = response.text or ""
    blocked = response.status_code == 403 or (
        "Just a moment" in body or "cf-error-details" in body or "Attention Required" in body
    )
    if blocked:
        raise CricHeroesError(
            "CricHeroes is Cloudflare-protected. A Bright Data residential proxy is required. "
            "Please configure BRIGHTDATA_PROXY_USER and BRIGHTDATA_PROXY_PASS on the server.",
            cloudflare=True,
            status_code=422,
        )
    if response.status_code >= 400:
        raise CricHeroesError(
            f"CricHeroes API returned HTTP {response.status_code}.",
            status_code=422,
        )
    try:
        payload = response.json()
    except ValueError as e:
        raise CricHeroesError("CricHeroes API returned invalid JSON.") from e
    if not isinstance(payload, dict):
        raise CricHeroesError("CricHeroes API returned an unexpected payload.")
    return payload
