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


def _route_model_key(provider_slug: str, model_id: str) -> str:
    return f"{provider_slug.casefold()}::{model_id}"


def post_with_provider_fallback(
    routes: list[dict[str, Any]],
    *,
    json_body: dict[str, Any],
    unavailable_models: set[str] | None = None,
    timeout: int | tuple[int, int] = 120,
    max_retries: int = 1,
    base_delay_seconds: float = 4.0,
    max_delay_seconds: float = 45.0,
    request_fn: Callable[..., Any] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    on_retry: Callable[[str], None] | None = None,
    on_fallback: Callable[[str, str, str], None] | None = None,
) -> tuple[Any, str, str]:
    """Route across independent providers after their model routes are exhausted."""
    unavailable = unavailable_models if unavailable_models is not None else set()
    failures: list[str] = []

    for route in routes:
        slug = str(route.get("slug") or "").strip()
        base_url = str(route.get("base_url") or "").rstrip("/")
        api_key = str(route.get("api_key") or "")
        model_ids = list(dict.fromkeys(
            str(model).strip()
            for model in route.get("model_ids", [])
            if isinstance(model, str) and model.strip()
        ))
        if not slug or not base_url.startswith("https://") or not api_key or not model_ids:
            continue

        route_unavailable = {
            model for model in model_ids
            if _route_model_key(slug, model) in unavailable
        }
        remaining = [model for model in model_ids if model not in route_unavailable]
        if not remaining:
            failures.append(f"{slug}: all configured models are unavailable for this run")
            continue

        try:
            response, used_model = post_with_model_fallback(
                f"{base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                    "User-Agent": "LeksikaLang-AI-Org-Orchestrator/1.0",
                },
                json_body=json_body,
                model_ids=remaining,
                unavailable_models=route_unavailable,
                timeout=timeout,
                max_retries=max_retries,
                base_delay_seconds=base_delay_seconds,
                max_delay_seconds=max_delay_seconds,
                request_fn=request_fn,
                sleep_fn=sleep_fn,
                on_retry=(
                    (lambda event, provider=slug: on_retry(f"{provider}: {event}"))
                    if on_retry else None
                ),
                on_fallback=(
                    (
                        lambda previous, current, reason, provider=slug:
                        on_fallback(
                            f"{provider}/{previous}",
                            f"{provider}/{current}",
                            reason,
                        )
                    ) if on_fallback else None
                ),
            )
            unavailable.update(
                _route_model_key(slug, model)
                for model in route_unavailable
            )
            return response, slug, used_model
        except ModelRoutingError as exc:
            if "Project-wide quota/billing block" in str(exc):
                # A project-wide block applies to every model on this provider, not only
                # the individual model that happened to report it first.
                route_unavailable.update(model_ids)
            unavailable.update(
                _route_model_key(slug, model)
                for model in route_unavailable
            )
            failures.append(f"{slug}: {str(exc)[:650]}")
            if on_fallback:
                on_fallback(slug, "next-provider", str(exc)[:350])
            continue
        except requests.HTTPError as exc:
            response = getattr(exc, "response", None)
            status = int(getattr(response, "status_code", 0) or 0)
            detail = _provider_error_detail(response) if response is not None else str(exc)
            # Invalid/restricted credentials or an incompatible endpoint should not block other vendors.
            if 400 <= status < 500:
                unavailable.update(
                    _route_model_key(slug, model)
                    for model in remaining
                )
                failures.append(f"{slug}: HTTP {status}: {detail[:350]}")
                if on_retry:
                    on_retry(f"{slug}: skipped after HTTP {status}; trying another provider")
                continue
            raise

    raise ModelRoutingError(
        "All configured audit providers failed: " + "; ".join(failures)
    )
