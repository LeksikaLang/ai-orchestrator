"""Send a concise Telegram report for a maintenance PR and persist its action target."""

from __future__ import annotations

import html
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
TG_CHAT_ID = os.environ.get("TG_CHAT_ID", "").strip()


def headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "LeksikaLang-AI-Org-Orchestrator/1.0"}


def token_for(repository: str) -> str:
    owner = repository.split("/", 1)[0].casefold()
    return GH_PAT if owner == ORG else GH_PERSONAL_PAT if owner == PERSONAL else ""


def get_var(name: str, default: str = "") -> str:
    owner, repo = os.environ.get("ORCHESTRATOR_REPO", "LeksikaLang/ai-orchestrator").split("/", 1)
    response = requests.get(f"{API}/repos/{owner}/{repo}/actions/variables/{name}",
                            headers=headers(GH_PAT), timeout=20)
    if response.status_code == 404:
        return default
    response.raise_for_status()
    return str(response.json().get("value", default))


def set_var(name: str, value: str) -> None:
    owner, repo = os.environ.get("ORCHESTRATOR_REPO", "LeksikaLang/ai-orchestrator").split("/", 1)
    base = f"{API}/repos/{owner}/{repo}/actions/variables"
    current = requests.get(f"{base}/{name}", headers=headers(GH_PAT), timeout=20)
    body = {"name": name, "value": value}
    if current.status_code == 404:
        response = requests.post(base, headers=headers(GH_PAT), json=body, timeout=20)
    else:
        current.raise_for_status()
        response = requests.patch(f"{base}/{name}", headers=headers(GH_PAT), json=body, timeout=20)
    response.raise_for_status()


def esc(value: Any) -> str:
    return html.escape(str(value or ""), quote=False)


def main() -> None:
    if not GH_PAT or not TG_TOKEN or not TG_CHAT_ID:
        raise RuntimeError("GH_PAT, TG_BOT_TOKEN and TG_CHAT_ID are required")
    with open(os.environ["GITHUB_EVENT_PATH"], "r", encoding="utf-8") as file:
        event = json.load(file)
    payload = event.get("client_payload") or {}
    repository = str(payload.get("repo", "")).strip()
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise RuntimeError("Invalid repository in event payload")
    token = token_for(repository)
    if not token:
        raise RuntimeError("No target token for repository owner")

    pr_url = os.environ.get("PR_URL", "").strip()
    match = re.fullmatch(r"https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/pull/(\d+)", pr_url)
    if not match or match.group(1).casefold() != repository.casefold():
        raise RuntimeError("PR_URL does not match the selected repository")
    number = int(match.group(2))
    pr_response = requests.get(f"{API}/repos/{repository}/pulls/{number}",
                               headers=headers(token), timeout=30)
    pr_response.raise_for_status()
    pull = pr_response.json()

    files: list[dict[str, Any]] = []
    for page in range(1, 4):
        response = requests.get(f"{API}/repos/{repository}/pulls/{number}/files",
                                headers=headers(token), params={"per_page": 100, "page": page}, timeout=30)
        response.raise_for_status()
        batch = response.json()
        files.extend(batch)
        if len(batch) < 100:
            break

    run_id = str(os.environ.get("GITHUB_RUN_ID", ""))
    if not re.fullmatch(r"\d{5,20}", run_id):
        raise RuntimeError("Invalid GitHub Actions run ID")
    record = {
        "repo": repository, "pr_number": number, "url": pr_url,
        "branch": str((pull.get("head") or {}).get("ref", "")),
        "title": str(pull.get("title", ""))[:180],
        "created_at": str(pull.get("created_at", "")), "state": "open",\n        "chat_id": TG_CHAT_ID,
    }
    raw = get_var("MAINTENANCE_REPORTS", "")
    try:
        records = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        records = {}
    if not isinstance(records, dict):
        records = {}
    records[run_id] = record
    while len(records) > 60:
        records.pop(next(iter(records)))
    set_var("MAINTENANCE_REPORTS", json.dumps(records, ensure_ascii=False))

    additions = sum(int(item.get("additions") or 0) for item in files)
    deletions = sum(int(item.get("deletions") or 0) for item in files)
    lines = [
        f"• <code>{esc(item.get('filename', ''))}</code> "
        f"(<code>+{int(item.get('additions') or 0)}/-{int(item.get('deletions') or 0)}</code>)"
        for item in files[:12]
    ]
    if len(files) > 12:
        lines.append(f"• и ещё {len(files) - 12} файлов")
    task = " ".join(str(payload.get("prompt", "")).split())[:420]
    text = (
        "🧰 <b>Техобслуживание завершено</b>\n\n"
        f"📦 Репозиторий: <code>{esc(repository)}</code>\n"
        f"✅ <a href=\"{esc(pr_url)}\">Pull Request #{number}</a>\n"
        f"Изменено файлов: <b>{len(files)}</b> · <code>+{additions}/-{deletions}</code>\n\n"
        "<b>Файлы</b>\n" + ("\n".join(lines) if lines else "Изменённых файлов не указано.") +
        "\n\n<b>Задача</b>\n" + esc(task or pull.get("title", "Автоматическое обслуживание")) +
        "\n\nПроверь diff в PR. Ничего не влито автоматически."
    )
    keyboard = {"inline_keyboard": [[
        {"text": "↩️ Откатить", "callback_data": f"mt:close:{run_id}"},
        {"text": "✏️ Ещё запрос", "callback_data": f"mt:again:{run_id}"},
        {"text": "✅ Замержить", "callback_data": f"mt:merge:{run_id}"},
    ]]}
    response = requests.post(
        f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
        json={"chat_id": TG_CHAT_ID, "text": text[:3900], "parse_mode": "HTML",
              "reply_markup": keyboard, "disable_web_page_preview": True},
        timeout=30,
    )
    response.raise_for_status()
    if not response.json().get("ok"):
        raise RuntimeError("Telegram rejected maintenance report")
    print(f"Maintenance report sent: {repository}#{number}, {len(files)} files.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"Could not send maintenance PR report: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise
