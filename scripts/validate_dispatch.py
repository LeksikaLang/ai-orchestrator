"""Fail-closed validation for Telegram-triggered apply_fix repository_dispatch events."""

from __future__ import annotations

import base64
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

import requests

try:
    from scripts.provider_catalog import get_provider, get_model, provider_base_url
except ModuleNotFoundError:  # Running this file directly from the scripts directory.
    from provider_catalog import get_provider, get_model, provider_base_url

REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,80}$")


def fail(message: str) -> None:
    print(f"::error::{message}", file=sys.stderr)
    raise SystemExit(1)


def main() -> None:
    event_path = os.environ.get("GITHUB_EVENT_PATH")
    if not event_path or not Path(event_path).is_file():
        fail("GITHUB_EVENT_PATH is missing")

    try:
        event = json.loads(Path(event_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        fail("Could not read the GitHub event payload")

    payload = event.get("client_payload")
    if not isinstance(payload, dict):
        fail("client_payload must be an object")

    org_name = os.environ.get("ORG_NAME", "leksikalang").strip()
    personal_owner = os.environ.get("PERSONAL_OWNER", "zmlsaggg").strip()
    api_url = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
    repository = str(payload.get("repo", "")).strip()
    if not REPO_RE.fullmatch(repository):
        fail("Invalid target repository name")
    owner, repo_name = repository.split("/", 1)

    if owner.casefold() == org_name.casefold():
        token = os.environ.get("GH_PAT", "").strip()
        token_kind = "org"
    elif owner.casefold() == personal_owner.casefold():
        token = os.environ.get("GH_PERSONAL_PAT", "").strip()
        token_kind = "personal"
    else:
        fail("Target repository is outside the configured organization and personal account")

    if not token:
        fail(f"Missing GitHub token for {token_kind} repository")

    ignored = {
        item.strip().casefold()
        for item in os.environ.get("IGNORED_REPOS", "ai-orchestrator,.github").split(",")
        if item.strip()
    }
    if repo_name.casefold() in ignored or repository.casefold() in ignored:
        fail("Target repository is on the ignored list")

    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "LeksikaLang-AI-Org-Orchestrator/1.0",
    }
    try:
        response = requests.get(
            f"{api_url}/repos/{owner}/{repo_name}",
            headers=headers,
            timeout=30,
        )
        response.raise_for_status()
    except requests.RequestException as exc:
        fail(f"Could not verify target repository using the {token_kind} token: {type(exc).__name__}")

    repo_data = response.json()
    if str(repo_data.get("full_name", "")).casefold() != repository.casefold():
        fail("GitHub returned a different target repository")
    if repo_data.get("private") is not False:
        fail("Private repositories are outside the audit and coding scope")
    if repo_data.get("fork") or repo_data.get("archived"):
        fail("Forks and archived repositories are outside the audit and coding scope")
    try:
        repo_size = int(repo_data.get("size") or 0)
    except (TypeError, ValueError):
        repo_size = 0
    if repo_size <= 0:
        fail("Empty repositories are outside the audit and coding scope")

    prompt = payload.get("prompt")
    if not isinstance(prompt, str) or not 20 <= len(prompt.strip()) <= 12000:
        fail("Prompt must contain between 20 and 12,000 characters")

    provider_slug = str(
        payload.get("provider_slug")
        or os.environ.get("CODING_PROVIDER_SLUG")
        or "google-ai-studio"
    ).strip().casefold()
    model_id = str(
        payload.get("model_id")
        or os.environ.get("CODING_MODEL_ID")
        or "gemini-3.8-flash"
    ).strip()

    if not SLUG_RE.fullmatch(provider_slug):
        fail("Invalid provider slug")

    provider = get_provider(provider_slug)
    if not provider:
        fail("Provider is not in the supported AIMonster catalog or is not runner-compatible")

    model = get_model(provider, model_id)
    if not model:
        fail("Model is not a chat model available for the selected provider")

    base_url = provider_base_url(provider)
    parsed = urlparse(base_url)
    if parsed.scheme != "https" or not parsed.hostname:
        fail("Provider endpoint must use HTTPS")

    outputs_path = os.environ.get("GITHUB_OUTPUT")
    if not outputs_path:
        fail("GITHUB_OUTPUT is missing")

    values = {
        "target_repo": repository,
        "target_token_kind": token_kind,
        "provider_slug": provider_slug,
        "provider_name": str(provider.get("name", provider_slug))[:100],
        "model_id": model_id,
        "base_url": base_url,
        # Base64 is single-line and cannot inject a new GITHUB_OUTPUT entry.
        "prompt_b64": base64.b64encode(prompt.encode("utf-8")).decode("ascii"),
    }
    with open(outputs_path, "a", encoding="utf-8") as output:
        for key, value in values.items():
            output.write(f"{key}={value}\n")

    print(
        f"Validated public non-empty repository {repository} with {token_kind} token "
        f"and provider {provider_slug} / {model_id}. No credentials were read from the event payload."
    )


if __name__ == "__main__":
    main()
