"""Safely import enabled free-provider keys from a local AI Monster router config."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

try:
    from scripts.provider_catalog import supported_providers, provider_base_url
except ModuleNotFoundError:
    from provider_catalog import supported_providers, provider_base_url

FREE_TIERS = {"truly_free", "rate_limited_free"}
MAX_IMPORTED_PROVIDERS = 80
MAX_SECRET_BYTES = 46_000


def find_aimonster_home(
    *,
    environ: dict[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    """Follow AI Monster's own home selection, including legacy .free-llm installs."""
    env = environ if environ is not None else os.environ
    override = str(env.get("FREE_LLM_HOME") or env.get("AIMONSTER_HOME") or "").strip()
    if override:
        return Path(override).expanduser()

    user_home = home or Path.home()
    current = user_home / ".aimonster"
    legacy = user_home / ".free-llm"
    if (current / "config.json").is_file() or current.exists():
        return current
    if legacy.exists():
        return legacy
    return current


def _master_key(home: Path, environ: dict[str, str]) -> bytes:
    override = str(environ.get("FREE_LLM_MASTER_KEY") or "")
    if override:
        return hashlib.sha256(override.encode("utf-8")).digest()

    key_path = home / "master.key"
    if not key_path.is_file():
        raise FileNotFoundError(
            f"AI Monster master key not found at {key_path}. "
            "The router may use a different FREE_LLM_HOME."
        )
    raw = key_path.read_text(encoding="utf-8").strip()
    try:
        key = base64.b64decode(raw, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("AI Monster master.key is not valid base64") from exc
    if len(key) != 32:
        raise ValueError("AI Monster master.key must decode to 32 bytes")
    return key


def decrypt_aimonster_value(value: str, master_key: bytes | None) -> str:
    """Decrypt the enc:v1 AES-256-GCM format used by router/src/config.js."""
    if not isinstance(value, str):
        raise ValueError("key value is not a string")
    if not value.startswith("enc:v1:"):
        return value

    if master_key is None or len(master_key) != 32:
        raise ValueError("master key is unavailable")
    parts = value.split(":")
    if len(parts) != 5 or parts[1] != "v1":
        raise ValueError("unsupported encrypted key format")
    try:
        nonce = base64.b64decode(parts[2], validate=True)
        tag = base64.b64decode(parts[3], validate=True)
        ciphertext = base64.b64decode(parts[4], validate=True)
        if len(nonce) != 12 or len(tag) != 16:
            raise ValueError("invalid AES-GCM nonce or tag length")
        plaintext = AESGCM(master_key).decrypt(nonce, ciphertext + tag, None)
        return plaintext.decode("utf-8").strip()
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError("could not decrypt an AI Monster provider key") from exc


def load_aimonster_keys(
    *,
    home: Path | None = None,
    environ: dict[str, str] | None = None,
    catalog: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Return one enabled, compatible free API key per provider without logging secrets."""
    env = environ if environ is not None else os.environ
    selected_home = home or find_aimonster_home(environ=env)
    config_path = selected_home / "config.json"
    if not config_path.is_file():
        raise FileNotFoundError(
            f"AI Monster config.json not found at {config_path}. "
            "Start AI Monster once or set FREE_LLM_HOME."
        )

    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Could not read AI Monster config: {type(exc).__name__}") from exc
    if not isinstance(config, dict) or not isinstance(config.get("providers", {}), dict):
        raise ValueError("AI Monster config has an unexpected providers schema")

    encrypted_values = [
        entry.get("value")
        for provider in config.get("providers", {}).values()
        if isinstance(provider, dict)
        for entry in (provider.get("keys") or [])
        if isinstance(entry, dict)
        and isinstance(entry.get("value"), str)
        and entry["value"].startswith("enc:v1:")
    ]
    master: bytes | None = None
    if encrypted_values:
        master = _master_key(selected_home, env)

    trusted = catalog if catalog is not None else supported_providers()
    trusted_by_slug = {
        str(provider.get("slug", "")).casefold(): provider
        for provider in trusted
        if isinstance(provider, dict)
    }

    imported: dict[str, str] = {}
    provider_names: dict[str, str] = {}
    skipped: dict[str, int] = {
        "disabled": 0,
        "not_supported_or_not_free": 0,
        "host_mismatch": 0,
        "empty_or_unreadable_key": 0,
    }

    for raw_slug, raw_config in config["providers"].items():
        slug = str(raw_slug).strip()
        if not slug or not isinstance(raw_config, dict):
            skipped["not_supported_or_not_free"] += 1
            continue
        if raw_config.get("enabled", True) is False:
            skipped["disabled"] += 1
            continue

        provider = trusted_by_slug.get(slug.casefold())
        if (
            provider is None
            or provider.get("free_tier") not in FREE_TIERS
            or not isinstance(provider.get("openai_base_url") or provider.get("base_url"), str)
        ):
            skipped["not_supported_or_not_free"] += 1
            continue

        base_url = provider_base_url(provider)
        expected_host = (urlsplit(base_url).hostname or "").casefold()
        if not expected_host:
            skipped["not_supported_or_not_free"] += 1
            continue

        for key_entry in raw_config.get("keys") or []:
            if not isinstance(key_entry, dict):
                continue
            pinned_host = str(key_entry.get("host") or "").strip().casefold()
            if pinned_host and pinned_host != expected_host:
                skipped["host_mismatch"] += 1
                continue
            try:
                key_value = decrypt_aimonster_value(str(key_entry.get("value") or ""), master)
            except ValueError:
                skipped["empty_or_unreadable_key"] += 1
                continue
            if key_value:
                imported[slug] = key_value
                provider_names[slug] = str(provider.get("name") or slug)
                break

        if len(imported) >= MAX_IMPORTED_PROVIDERS:
            break

    if not imported:
        return {
            "home": str(selected_home),
            "keys": {},
            "provider_names": {},
            "skipped": skipped,
            "secret_bytes": 0,
        }

    # Keep one key per vendor. We fail before saving if a future catalog/key dump gets too large.
    secret_value = json.dumps(imported, ensure_ascii=False, separators=(",", ":"))
    size = len(secret_value.encode("utf-8"))
    if size > MAX_SECRET_BYTES:
        raise ValueError(
            f"Imported provider secret would be {size} bytes; limit is {MAX_SECRET_BYTES}."
        )

    return {
        "home": str(selected_home),
        "keys": imported,
        "provider_names": provider_names,
        "skipped": skipped,
        "secret_bytes": size,
    }
