"""Pinned AIMonster provider catalog loader and GitHub-runner compatibility filter."""

from __future__ import annotations

import json
import re
import time
from typing import Any

import requests

CATALOG_COMMIT = "60be04bd2028f5c5038bb0a0b0cbbbf8a962bd3a"
CATALOG_URL = (
    "https://raw.githubusercontent.com/zmlsaggg/AIMonster/"
    f"{CATALOG_COMMIT}/data/providers.json"
)
_CACHE: dict[str, Any] | None = None
_CACHE_AT = 0.0
_CACHE_TTL_SECONDS = 3600


def load_catalog(force: bool = False) -> dict[str, Any]:
    global _CACHE, _CACHE_AT
    if _CACHE is not None and not force and time.time() - _CACHE_AT < _CACHE_TTL_SECONDS:
        return _CACHE

    response = requests.get(
        CATALOG_URL,
        headers={"User-Agent": "LeksikaLang-AI-Org-Orchestrator/1.0"},
        timeout=30,
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict) or not isinstance(payload.get("providers"), list):
        raise ValueError("AIMonster provider catalog has an unexpected schema")
    _CACHE = payload
    _CACHE_AT = time.time()
    return payload


def is_runner_compatible(provider: dict[str, Any]) -> bool:
    base_url = provider.get("openai_base_url") or provider.get("base_url") or ""
    if provider.get("openai_compatible") is not True:
        return False
    if provider.get("type") == "Local":
        return False
    if provider.get("needs"):
        return False
    if not isinstance(base_url, str) or not base_url.startswith("https://"):
        return False
    if "{" in base_url or "}" in base_url:
        return False
    return any(model.get("kind") == "chat" for model in provider.get("models", []))


def supported_providers() -> list[dict[str, Any]]:
    providers = [
        item for item in load_catalog()["providers"]
        if isinstance(item, dict) and is_runner_compatible(item)
    ]
    return sorted(providers, key=lambda item: item.get("name", "").casefold())


def get_provider(slug: str) -> dict[str, Any] | None:
    target = slug.strip().casefold()
    return next(
        (provider for provider in supported_providers()
         if str(provider.get("slug", "")).casefold() == target),
        None,
    )


def chat_models(provider: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        model for model in provider.get("models", [])
        if isinstance(model, dict)
        and model.get("kind") == "chat"
        and isinstance(model.get("id"), str)
        and model.get("id")
    ]


def get_model(provider: dict[str, Any], model_id: str) -> dict[str, Any] | None:
    return next((model for model in chat_models(provider) if model["id"] == model_id), None)


def provider_base_url(provider: dict[str, Any]) -> str:
    base_url = provider.get("openai_base_url") or provider.get("base_url") or ""
    return base_url.rstrip("/")
