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
    retry_status_codes: set[int] | frozenset[int] | None = None,
) -> Any:
    """Retry only transient transport/provider errors, with a strict upper bound."""
    request = request_fn or requests.post
    sleep = sleep_fn or time.sleep
    retries = max(0, min(int(max_retries), 6))
    retry_codes = set(TRANSIENT_STATUS_CODES if retry_status_codes is None else retry_status_codes)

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
        if status in retry_codes:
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


class ModelRoutingError(RuntimeError):
    """All eligible chat models failed, or the API reported a project-wide block."""


def _provider_error_detail(response: Any) -> str:
    """Extract a short, useful provider error without logging request data."""
    try:
        payload = response.json()
    except (AttributeError, TypeError, ValueError):
        payload = {}

    messages: list[str] = []
    if isinstance(payload, dict):
        error = payload.get("error", payload)
        if isinstance(error, dict):
            for key in ("message", "status", "code"):
                value = error.get(key)
                if value not in (None, ""):
                    messages.append(str(value))
            details = error.get("details")
            if isinstance(details, list):
                for detail in details[:4]:
                    if isinstance(detail, dict):
                        for key in ("reason", "description", "quotaMetric", "quotaId"):
                            value = detail.get(key)
                            if value not in (None, ""):
                                messages.append(str(value))
                        violations = detail.get("violations")
                        if isinstance(violations, list):
                            for violation in violations[:3]:
                                if isinstance(violation, dict):
                                    for key in ("description", "quotaMetric", "quotaId"):
                                        value = violation.get(key)
                                        if value not in (None, ""):
                                            messages.append(str(value))

    if not messages:
        raw = str(getattr(response, "text", "") or "").strip()
        if raw:
            messages.append(raw[:500])
    return " | ".join(dict.fromkeys(messages))[:900] or "provider returned no error details"


def _is_project_wide_quota_block(response: Any) -> bool:
    """Do not waste time cycling models when the whole project/account is blocked."""
    detail = _provider_error_detail(response).casefold()
    markers = (
        "spend cap",
        "spending limit",
        "prepay",
        "billing account",
        "billing tier",
        "project-wide",
        "project wide",
        "per project",
        "project-level quota",
        "project level quota",
        "account disabled",
        "account suspended",
    )
    return any(marker in detail for marker in markers)


def post_with_model_fallback(
    url: str,
    *,
    headers: dict[str, str],
    json_body: dict[str, Any],
    model_ids: list[str],
    unavailable_models: set[str] | None = None,
    timeout: int | tuple[int, int] = 120,
    max_retries: int = 1,
    base_delay_seconds: float = 4.0,
    max_delay_seconds: float = 45.0,
    request_fn: Callable[..., Any] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    on_retry: Callable[[str], None] | None = None,
    on_fallback: Callable[[str, str, str], None] | None = None,
) -> tuple[Any, str]:
    """Try chat models in order, switching immediately on model-specific 429s."""
    all_models = list(dict.fromkeys(
        model.strip() for model in model_ids if isinstance(model, str) and model.strip()
    ))
    exhausted = unavailable_models if unavailable_models is not None else set()
    ordered_models = [model for model in all_models if model not in exhausted]
    if not ordered_models:
        raise ModelRoutingError(
            "All configured audit models are exhausted for this run: "
            + ", ".join(all_models)
        )

    failures: list[str] = []
    previous_model = ""
    for model_id in ordered_models:
        body = dict(json_body)
        body["model"] = model_id
        try:
            response = post_with_retries(
                url,
                headers=headers,
                json_body=body,
                timeout=timeout,
                max_retries=max_retries,
                base_delay_seconds=base_delay_seconds,
                max_delay_seconds=max_delay_seconds,
                request_fn=request_fn,
                sleep_fn=sleep_fn,
                on_retry=(
                    (lambda event, current=model_id: on_retry(f"{current}: {event}"))
                    if on_retry else None
                ),
                # A 429 should switch models, not waste time retrying an exhausted quota.
                retry_status_codes={500, 502, 503, 504},
            )
            if previous_model and on_fallback:
                on_fallback(previous_model, model_id, failures[-1] if failures else "")
            return response, model_id
        except requests.HTTPError as exc:
            response = getattr(exc, "response", None)
            status = int(getattr(response, "status_code", 0) or 0)
            detail = _provider_error_detail(response) if response is not None else str(exc)
            if status == 429 and response is not None and _is_project_wide_quota_block(response):
                raise ModelRoutingError(
                    f"Project-wide quota/billing block; stopped model routing at {model_id}: {detail}"
                ) from exc
            if status not in {429, 500, 502, 503, 504}:
                raise
            reason = f"HTTP {status}: {detail}"
            # Once bounded retries are exhausted, do not hit the same failing model
            # again for every repository in this audit run (429 or persistent 5xx).
            exhausted.add(model_id)
            failures.append(f"{model_id} ({reason})")
            if on_retry:
                on_retry(f"{model_id} exhausted; moving to next model ({reason})")
            previous_model = model_id
        except RuntimeError as exc:
            # Network failures are also circuit-broken for the remainder of this run.
            exhausted.add(model_id)
            reason = str(exc)
            failures.append(f"{model_id} ({reason})")
            if on_retry:
                on_retry(f"{model_id} unavailable; moving to next model ({reason})")
            previous_model = model_id

    raise ModelRoutingError("All audit models failed: " + "; ".join(failures))
