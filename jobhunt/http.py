"""Shared HTTP session with polite defaults."""

from __future__ import annotations

import time

import requests

USER_AGENT = "jobhunt/0.1 (+https://github.com/ebin-alex/jobhunt)"

_session: requests.Session | None = None


def session() -> requests.Session:
    global _session
    if _session is None:
        _session = requests.Session()
        _session.headers.update(
            {
                "User-Agent": USER_AGENT,
                "Accept-Language": "en-IN,en;q=0.9",
            }
        )
    return _session


def get(url: str, *, retries: int = 3, timeout: int = 25, **kwargs) -> requests.Response:
    """GET with a couple of retries and a small backoff. Never raises on 4xx."""
    last: Exception | None = None
    for attempt in range(retries):
        try:
            resp = session().get(url, timeout=timeout, **kwargs)
            if resp.status_code < 500:
                return resp
            last = RuntimeError(f"HTTP {resp.status_code} for {url}")
        except requests.RequestException as exc:  # network flake
            last = exc
        time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"GET failed for {url}: {last}")


def throttle(seconds: float = 0.35) -> None:
    """Be a good citizen: small pause between detail-page fetches."""
    time.sleep(seconds)
