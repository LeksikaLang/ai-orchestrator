"""Bounded retry policy for transient OpenAI-compatible provider failures."""

from __future__ import annotations

import time
from typing import Any, Callable

import requests

TRANSIENT_STATUS_CODES = {429, 500, 502, 503, 504}


def _retry_after_seconds(headers: dict[str, Any]) -> float:
    raw = headers.get("Retry-After") or headers.get("retry-after")
    if raw is not None:
        try:
            return max(0.0, float(raw))
        except (TypeError, ValueError):
            pass

    reset = headers.get("X-RateLimit-Reset") or headers.get("x-ratelimit-reset")
    if reset is not None:
        try:
            return max(0.0, float(reset) - time.time())
        except (TypeError, ValueError):
            pass
    return 0.0


def post_with_retries(
    url: str,
    *,
    headers: dict[str, str],
    json_body: dict[str, Any],
    timeout: int | tuple[int, int] = 120,
    max_retries: int = 3,
    base_delay_seconds: float = 4.0,
    max_delay_seconds: float = 45.0,
    request_fn: Callable[..., Any] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    on_retry: Callable[[str], None] | None = None,
) -> Any:
    """Retry only transient transport/provider errors, with a strict upper bound."""
    request = request_fn or requests.post
    sleep = sleep_fn or time.sleep
    retries = max(0, min(int(max_retries), 6))

    for attempt in range(retries + 1):
        try:
            response = request(
                url,
                headers=headers,
                json=json_body,
                timeout=timeout,
            )
        except (requests.Timeout, requests.ConnectionError) as exc:
            if attempt >= retries:
                raise RuntimeError(
                    f"Provider connection failed after {attempt + 1} attempts"
                ) from exc
            delay = min(base_delay_seconds * (2 ** attempt), max_delay_seconds)
            if on_retry:
                on_retry(f"connection timeout/error; retry {attempt + 1}/{retries} in {delay:.1f}s")
            sleep(delay)
            continue

        status = int(getattr(response, "status_code", 0) or 0)
        if status in TRANSIENT_STATUS_CODES:
            if attempt >= retries:
                response.raise_for_status()
                raise RuntimeError(f"Provider returned transient HTTP {status}")
            exponential = base_delay_seconds * (2 ** attempt)
            delay = min(max(exponential, _retry_after_seconds(response.headers)), max_delay_seconds)
            if on_retry:
                on_retry(f"HTTP {status}; retry {attempt + 1}/{retries} in {delay:.1f}s")
            sleep(delay)
            continue

        response.raise_for_status()
        return response

    raise RuntimeError("Provider request exhausted its retry budget")
