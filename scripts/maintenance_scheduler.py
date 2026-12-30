"""Poll configured maintenance schedules and enqueue a small sequential batch."""

from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests
from croniter import croniter

API = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
OWNER, NAME = os.environ.get("ORCHESTRATOR_REPO", "LeksikaLang/ai-orchestrator").split("/", 1)
ORG = os.environ.get("ORG_NAME", "leksikalang").casefold()
PERSONAL = os.environ.get("PERSONAL_OWNER", "zmlsaggg").casefold()
GH_PAT = os.environ.get("GH_PAT", "").strip()
GH_PERSONAL_PAT = os.environ.get("GH_PERSONAL_PAT", "").strip()
LIMIT = max(1, min(10, int(os.environ.get("MAINTENANCE_DISPATCH_LIMIT", "1"))))


def headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "LeksikaLang-AI-Org-Orchestrator/1.0"}


def token_for(repository: str) -> str:
    owner = repository.split("/", 1)[0].casefold()
    return GH_PAT if owner == ORG else GH_PERSONAL_PAT if owner == PERSONAL else ""


def get_var(name: str, default: str = "") -> str:
    response = requests.get(f"{API}/repos/{OWNER}/{NAME}/actions/variables/{name}",
                            headers=headers(GH_PAT), timeout=20)
    if response.status_code == 404:
        return default
    response.raise_for_status()
    return str(response.json().get("value", default))


def set_var(name: str, value: str) -> None:
    base = f"{API}/repos/{OWNER}/{NAME}/actions/variables"
    current = requests.get(f"{base}/{name}", headers=headers(GH_PAT), timeout=20)
    body = {"name": name, "value": value}
    if current.status_code == 404:
        response = requests.post(base, headers=headers(GH_PAT), json=body, timeout=20)
    else:
        current.raise_for_status()
        response = requests.patch(f"{base}/{name}", headers=headers(GH_PAT), json=body, timeout=20)
    response.raise_for_status()


def read_json(name: str, default):
    raw = get_var(name, "")
    if not raw:
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"{name} is invalid JSON") from exc


def repository_parts(repository: str) -> tuple[str, str]:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise ValueError("Invalid repository in maintenance config")
    return tuple(repository.split("/", 1))


def latest_due_slot(schedule: dict, now: datetime | None = None) -> str:
    cron = str(schedule.get("cron", "")).strip()
    zone = ZoneInfo(str(schedule.get("timezone", "Europe/Helsinki")))
    if not croniter.is_valid(cron):
        raise ValueError("Invalid maintenance cron")
    local = (now or datetime.now(timezone.utc)).astimezone(zone)
    due = croniter(cron, local.replace(second=0, microsecond=0) + timedelta(minutes=1)).get_prev(datetime)
    return due.replace(second=0, microsecond=0).isoformat()


def open_maintenance_pr(repository: str, token: str) -> bool:
    owner, name = repository_parts(repository)
    response = requests.get(f"{API}/repos/{owner}/{name}/pulls", headers=headers(token),
                            params={"state": "open", "per_page": 100}, timeout=30)
    response.raise_for_status()
    return any(
        str(item.get("title", "")).casefold().startswith("ai orchestrator: automated maintenance")
        or str((item.get("head") or {}).get("ref", "")).casefold().startswith("ai/maintenance-")
        for item in response.json()
    )


def dispatch(repository: str, prompt: str, slot: str) -> None:
    response = requests.post(
        f"{API}/repos/{OWNER}/{NAME}/dispatches",
        headers=headers(GH_PAT),
        json={"event_type": "maintenance_task", "client_payload": {
            "repo": repository, "prompt": prompt,
            "provider_slug": os.environ.get("CODING_PROVIDER_SLUG", "google-ai-studio"),
            "model_id": os.environ.get("CODING_MODEL_ID", "gemini-3.8-flash"),
            "task_source": "scheduled", "schedule_slot": slot,
        }},
        timeout=30,
    )
    if response.status_code != 204:
        response.raise_for_status()


def main() -> None:
    if not GH_PAT:
        raise RuntimeError("GH_PAT is missing")
    config = read_json("MAINTENANCE_CONFIG", {})
    if not isinstance(config, dict) or config.get("enabled") is not True:
        print("Maintenance disabled.")
        return
    schedule = config.get("schedule")
    entries = config.get("repos")
    if not isinstance(schedule, dict) or not isinstance(entries, list):
        raise RuntimeError("MAINTENANCE_CONFIG must include schedule and repos")
    slot = latest_due_slot(schedule)
    state = read_json("MAINTENANCE_STATE", {})
    if not isinstance(state, dict):
        state = {}

    queued = 0
    for entry in entries:
        if queued >= LIMIT:
            break
        if not isinstance(entry, dict):
            continue
        repository = str(entry.get("repo", "")).strip()
        prompt = str(entry.get("prompt", "")).strip()
        if not repository or not 20 <= len(prompt) <= 12000:
            continue
        if state.get(repository) == slot:
            continue
        if repository not in state and config.get("enabled_at"):
            try:
                enabled_at = datetime.fromisoformat(str(config["enabled_at"]))
                due_at = datetime.fromisoformat(slot)
                if due_at <= enabled_at.astimezone(due_at.tzinfo):
                    print(f"Skipping {repository}: the latest slot predates maintenance activation.")
                    state[repository] = slot
                    set_var("MAINTENANCE_STATE", json.dumps(state, ensure_ascii=False))
                    continue
            except (TypeError, ValueError):
                print("Ignoring an invalid enabled_at value in MAINTENANCE_CONFIG.", file=sys.stderr)
        token = token_for(repository)
        if not token:
            print(f"Skipping {repository}: missing owner token.", file=sys.stderr)
            state[repository] = slot
            set_var("MAINTENANCE_STATE", json.dumps(state, ensure_ascii=False))
            continue
        try:
            if open_maintenance_pr(repository, token):
                print(f"Skipping {repository}: an earlier maintenance PR is still open.")
            else:
                dispatch(repository, prompt, slot)
                queued += 1
                print(f"Queued {repository} ({queued}/{LIMIT}).")
        except requests.RequestException as exc:
            print(f"Could not queue {repository}: {type(exc).__name__}", file=sys.stderr)
            continue
        state[repository] = slot
        set_var("MAINTENANCE_STATE", json.dumps(state, ensure_ascii=False))
    print(f"Scheduler finished: {queued} task(s) queued for {slot}.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"Maintenance scheduler failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise
