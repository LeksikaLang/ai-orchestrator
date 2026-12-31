"""Send the completed, artifact-backed audit report to Telegram."""

from __future__ import annotations

import json
import os
import re
import sys
from typing import Any

import requests

try:
    from scripts.audit_report import format_report_page, report_page_items, report_page_count, is_actionable_report_item
except ModuleNotFoundError:
    from audit_report import format_report_page, report_page_items, report_page_count, is_actionable_report_item


def _keyboard(report: dict[str, Any], run_id: str, page: int) -> dict[str, Any]:
    rows: list[list[dict[str, str]]] = []
    for index, item in report_page_items(report, page):
        if is_actionable_report_item(item):
            rows.append([
                {"text": "🔍", "callback_data": f"detail:{run_id}:{index}"},
                {"text": "✅", "callback_data": f"apply:{run_id}:{index}:{page}"},
                {"text": "❌", "callback_data": f"reject:{run_id}:{index}:{page}"},
                {"text": "✏️", "callback_data": f"custom:{run_id}:{index}:{page}"},
            ])
        else:
            rows.append([
                {"text": "🔍", "callback_data": f"detail:{run_id}:{index}"},
            ])
    page_count = report_page_count(report)
    navigation: list[dict[str, str]] = []
    if page > 0:
        navigation.append({"text": "⬅️", "callback_data": f"report:{run_id}:{page - 1}"})
    if page + 1 < page_count:
        navigation.append({"text": f"{page + 1}/{page_count}", "callback_data": f"report:{run_id}:{page}"})
        navigation.append({"text": "➡️", "callback_data": f"report:{run_id}:{page + 1}"})
    if navigation:
        rows.append(navigation)
    rows.append([{"text": "🤖", "callback_data": f"review:{run_id}"}])
    return {"inline_keyboard": rows}


def main() -> None:
    token = os.environ["TG_BOT_TOKEN"]
    chat_id = os.environ["TG_CHAT_ID"]
    run_id = str(os.environ["GITHUB_RUN_ID"])
    if not re.fullmatch(r"\d{5,20}", run_id):
        raise RuntimeError("GITHUB_RUN_ID is missing or invalid")
    path = os.getenv("AUDIT_REPORT_PATH", "audit-report.json")
    with open(path, "r", encoding="utf-8") as file:
        report = json.load(file)
    if str(report.get("run_id")) != run_id:
        raise RuntimeError("Audit report run_id does not match the current Actions run")

    response = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json={
            "chat_id": chat_id,
            "text": format_report_page(report, 0),
            "parse_mode": "HTML",
            "reply_markup": _keyboard(report, run_id, 0),
            "disable_web_page_preview": True,
        },
        timeout=30,
    )
    response.raise_for_status()
    result = response.json()
    if not result.get("ok"):
        raise RuntimeError("Telegram API rejected the final audit report")
    print(
        f"Final audit report sent for Actions run {run_id}: "
        f"{len(report.get('items', []))} repository results"
    )


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001
        print(f"Could not send audit report: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise
