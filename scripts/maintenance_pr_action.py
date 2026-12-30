"""Apply a Telegram-authorized action to a maintenance PR tracked by the orchestrator."""

from __future__ import annotations

import json
import os
import re
import sys
from typing import Any

import requests

API = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
GH_PAT = os.environ.get("GH_PAT", "").strip()
GH_PERSONAL_PAT = os.environ.get("GH_PERSONAL_PAT", "").strip()
ORG = os.environ.get("ORG_NAME", "leksikalang").casefold()
PERSONAL = os.environ.get("PERSONAL_OWNER", "zmlsaggg").casefold()
TG_TOKEN = os.environ.get("TG_BOT_TOKEN", "").strip()
ORCHESTRATOR_REPO = os.environ.get("ORCHESTRATOR_REPO", "LeksikaLang/ai-orchestrator")


def headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "LeksikaLang-AI-Org-Orchestrator/1.0",
    }


def token_for(repository: str) -> str:
    owner = repository.split("/", 1)[0].casefold()
    if owner == ORG:
        return GH_PAT
    if owner == PERSONAL:
        return GH_PERSONAL_PAT
    return ""


def get_var(name: str) -> str:
    owner, repo = ORCHESTRATOR_REPO.split("/", 1)
    response = requests.get(
        f"{API}/repos/{owner}/{repo}/actions/variables/{name}",
        headers=headers(GH_PAT),
        timeout=20,
    )
    if response.status_code == 404:
        return ""
    response.raise_for_status()
    return str(response.json().get("value", ""))


def set_var(name: str, value: str) -> None:
    owner, repo = ORCHESTRATOR_REPO.split("/", 1)
    base = f"{API}/repos/{owner}/{repo}/actions/variables"
    current = requests.get(f"{base}/{name}", headers=headers(GH_PAT), timeout=20)
    body = {"name": name, "value": value}
    if current.status_code == 404:
        response = requests.post(base, headers=headers(GH_PAT), json=body, timeout=20)
    else:
        current.raise_for_status()
        response = requests.patch(f"{base}/{name}", headers=headers(GH_PAT), json=body, timeout=20)
    response.raise_for_status()


def notify(chat_id: str, text: str, url: str) -> None:
    if not TG_TOKEN or not chat_id:
        return
    response = requests.post(
        f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
        json={
            "chat_id": chat_id,
            "text": f"{text}\n\n<a href=\"{url}\">Открыть Pull Request</a>",
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        },
        timeout=30,
    )
    response.raise_for_status()


def main() -> None:
    if not GH_PAT:
        raise RuntimeError("GH_PAT is missing")
    event_path = os.environ.get("GITHUB_EVENT_PATH", "")
    with open(event_path, "r", encoding="utf-8") as file:
        event = json.load(file)
    payload = event.get("client_payload")
    if not isinstance(payload, dict):
        raise RuntimeError("repository_dispatch payload is invalid")

    repository = str(payload.get("repo", "")).strip()
    action = str(payload.get("action", "")).strip()
    report_id = str(payload.get("report_id", "")).strip()
    try:
        number = int(payload.get("pr_number"))
    except (TypeError, ValueError):
        raise ValueError("Invalid pull request number") from None
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise ValueError("Invalid repository name")
    if action not in {"close", "merge"} or number <= 0:
        raise ValueError("Unsupported PR action or invalid PR number")
    if not re.fullmatch(r"\d{5,20}", report_id):
        raise ValueError("Invalid maintenance report id")

    token = token_for(repository)
    if not token:
        raise PermissionError("Repository owner is outside the configured scope")
    try:
        reports = json.loads(get_var("MAINTENANCE_REPORTS") or "{}")
    except json.JSONDecodeError as exc:
        raise RuntimeError("MAINTENANCE_REPORTS contains invalid JSON") from exc
    record: dict[str, Any] | None = reports.get(report_id) if isinstance(reports, dict) else None
    if not isinstance(record, dict):
        raise LookupError("This maintenance report has expired or does not exist")
    if record.get("repo", "").casefold() != repository.casefold() or int(record.get("pr_number") or 0) != number:
        raise PermissionError("Report does not authorize this repository/PR pair")
    if record.get("state") != "open":
        raise RuntimeError(f"PR action already handled (state: {record.get('state')})")

    expected_branch = str(record.get("branch", ""))
    if not re.fullmatch(r"ai/maintenance-\d{5,20}", expected_branch):
        raise PermissionError("The tracked branch is not a maintenance branch")

    response = requests.get(
        f"{API}/repos/{repository}/pulls/{number}",
        headers=headers(token),
        timeout=30,
    )
    response.raise_for_status()
    pull = response.json()
    actual_branch = str((pull.get("head") or {}).get("ref", ""))
    head_repo = (pull.get("head") or {}).get("repo") or {}
    actual_repo = str(head_repo.get("full_name", ""))
    if (
        pull.get("state") != "open"
        or pull.get("merged") is True
        or actual_branch != expected_branch
        or actual_repo.casefold() != repository.casefold()
        or not str(pull.get("title", "")).startswith("AI Orchestrator: automated maintenance")
    ):
        raise PermissionError("Pull request no longer matches the tracked maintenance PR")

    if action == "close":
        response = requests.patch(
            f"{API}/repos/{repository}/pulls/{number}",
            headers=headers(token),
            json={"state": "closed"},
            timeout=30,
        )
        response.raise_for_status()
        result_state = "closed"
        message = "↩️ <b>PR закрыт без слияния.</b> Изменения не попали в основную ветку."
    else:
        if pull.get("mergeable") is False:
            raise RuntimeError("GitHub reports mergeable=false. Resolve conflicts in the PR first.")
        response = requests.put(
            f"{API}/repos/{repository}/pulls/{number}/merge",
            headers=headers(token),
            json={"merge_method": "squash"},
            timeout=30,
        )
        response.raise_for_status()
        result = response.json()
        if result.get("merged") is not True:
            raise RuntimeError("GitHub did not confirm the PR merge")
        result_state = "merged"
        message = "✅ <b>PR успешно влит через squash merge.</b>"

    record["state"] = result_state
    record["action_at"] = os.environ.get("GITHUB_RUN_ID", "")
    reports[report_id] = record
    set_var("MAINTENANCE_REPORTS", json.dumps(reports, ensure_ascii=False))
    notify(str(record.get("chat_id") or os.environ.get("TG_CHAT_ID", "")), message, str(record.get("url", "")))
    print(f"Maintenance PR {repository}#{number} action completed: {result_state}.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"Maintenance PR action failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise
