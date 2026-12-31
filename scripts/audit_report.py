"""Formatting and validation helpers for compact Telegram audit reports."""

from __future__ import annotations

import html
import math
from typing import Any

try:
    from scripts.audit_quality import review_decision_is_actionable
except ModuleNotFoundError:
    from audit_quality import review_decision_is_actionable

REPORT_PAGE_SIZE = 8
VERDICT_LABELS = {
    "apply": ("✅", "стоит применить"),
    "verify": ("🟡", "нужна ручная проверка"),
    "reject": ("🚫", "вероятный false positive"),
}


def _escape(value: Any) -> str:
    return html.escape(str(value or ""), quote=False)


def _clip(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def report_items(report: dict[str, Any]) -> list[dict[str, Any]]:
    items = report.get("items")
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def report_page_count(report: dict[str, Any]) -> int:
    return max(1, math.ceil(len(report_items(report)) / REPORT_PAGE_SIZE))


def report_page_items(
    report: dict[str, Any], page: int
) -> list[tuple[int, dict[str, Any]]]:
    items = report_items(report)
    page = max(0, min(int(page), report_page_count(report) - 1))
    start = page * REPORT_PAGE_SIZE
    return list(enumerate(items[start:start + REPORT_PAGE_SIZE], start=start))


def is_actionable_report_item(item: dict[str, Any]) -> bool:
    """Only recommendations cleared by the independent source review may expose fix actions."""
    return (
        item.get("status") == "recommendation"
        and review_decision_is_actionable(item.get("review"))
    )


def review_counts(report: dict[str, Any]) -> dict[str, int]:
    counts = {"apply": 0, "verify": 0, "reject": 0}
    for item in report_items(report):
        review = item.get("review")
        if not isinstance(review, dict):
            continue
        verdict = str(review.get("verdict", "verify")).strip().casefold()
        counts[verdict if verdict in counts else "verify"] += 1
    return counts


def verdict_badge(review: dict[str, Any] | None) -> str:
    verdict = str((review or {}).get("verdict", "verify"))
    return VERDICT_LABELS.get(verdict, VERDICT_LABELS["verify"])[0]


def format_report_page(report: dict[str, Any], page: int = 0) -> str:
    items = report_items(report)
    page_count = report_page_count(report)
    page = max(0, min(int(page), page_count - 1))
    counts = review_counts(report)
    recommendations = sum(is_actionable_report_item(item) for item in items)
    needs_review = sum(item.get("status") == "needs_review" for item in items)
    rejected = sum(item.get("status") == "rejected" for item in items)
    skipped = sum(item.get("status") == "skipped" for item in items)
    errors = sum(item.get("status") == "error" for item in items)
    checked = report.get("checked_repositories", len(items))
    run_id = _escape(report.get("run_id", ""))
    lines = [
        "🧾 <b>Финальный отчёт аудита</b>",
        f"Проверено: <b>{checked}</b> · подтверждено: <b>{recommendations}</b> · вручную: <b>{needs_review}</b> · отклонено: <b>{rejected}</b> · пропущено: <b>{skipped}</b> · ошибок: <b>{errors}</b>",
        (
            "🤖 Второе мнение: "
            f"✅ {counts['apply']} · 🟡 {counts['verify']} · 🚫 {counts['reject']}"
        ),
        f"Запуск: <code>{run_id}</code> · страница {page + 1}/{page_count}",
        "",
    ]
    page_entries = report_page_items(report, page)
    if not page_entries:
        lines.append("Для проверки не найдено подходящих публичных непустых репозиториев.")
    for index, item in page_entries:
        repository = _escape(item.get("repository", "unknown/repository"))
        status = item.get("status")
        lines.append(f"<b>{index + 1}. {repository}</b>")
        if status == "recommendation":
            recommendation = item.get("recommendation") or {}
            review = item.get("review") or {}
            badge, label = VERDICT_LABELS.get(
                str(review.get("verdict", "verify")), VERDICT_LABELS["verify"]
            )
            change = _escape(_clip(recommendation.get("change"), 190))
            lines.append(f"{badge} <i>{label}</i> · {change}")
            confidence = recommendation.get("confidence")
            if isinstance(confidence, (int, float)):
                lines.append(f"Первичный аудит: {round(max(0, min(1, confidence)) * 100)}%")
        elif status == "needs_review":
            lines.append(f"🟡 <i>Не подтверждено для исправления</i> · {_escape(_clip(item.get('reason'), 190))}")
        elif status == "rejected":
            lines.append(f"🚫 <i>Отклонено перепроверкой</i> · {_escape(_clip(item.get('reason'), 190))}")
        elif status == "skipped":
            lines.append(f"▫️ Пропущено: {_escape(_clip(item.get('reason'), 190))}")
        else:
            lines.append(f"⚠️ Ошибка: {_escape(_clip(item.get('reason'), 190))}")
        lines.append("")
    stop_reason = report.get("stop_reason")
    if stop_reason:
        lines.append(f"⚠️ Аудит остановлен досрочно: {_escape(_clip(stop_reason, 260))}")
    lines.append("🔍 — детали · кнопки исправления доступны только после независимого подтверждения исходниками")
    result = "\n".join(lines).strip()
    return result[:3900]


def format_report_detail(report: dict[str, Any], index: int) -> str:
    items = report_items(report)
    if not 0 <= int(index) < len(items):
        raise IndexError("report item is out of range")
    item = items[int(index)]
    repository = _escape(item.get("repository", "unknown/repository"))
    status = item.get("status")
    lines = [f"📦 <b>{repository}</b>"]
    if status == "skipped":
        lines.extend(["▫️ <b>Рекомендация не выдана</b>", _escape(item.get("reason", "Причина не указана"))])
        return "\n".join(lines)
    if status == "rejected":
        lines.extend(["🚫 <b>Отклонено независимой перепроверкой</b>", _escape(item.get("reason", "Причина не указана"))])
        return "\n".join(lines)
    if status == "needs_review":
        lines.extend(["🟡 <b>Недостаточно подтверждений для запуска исправления</b>", _escape(item.get("reason", "Причина не указана")), ""])
    elif status != "recommendation":
        lines.extend(["⚠️ <b>Репозиторий не удалось проверить</b>", _escape(item.get("reason", "Причина не указана"))])
        return "\n".join(lines)

    recommendation = item.get("recommendation") or {}
    lines.extend([
        "",
        f"🎯 <b>{_escape(recommendation.get('title'))}</b>",
        "",
        f"⚠️ <b>Проблема</b>\n{_escape(_clip(recommendation.get('problem'), 520))}",
        "",
        "🔎 <b>Подтверждение</b>",
    ])
    for evidence in recommendation.get("evidence", [])[:3]:
        path = _escape(_clip(evidence.get("path"), 180))
        detail = _escape(_clip(evidence.get("detail"), 260))
        quote = _escape(_clip(evidence.get("quote"), 180))
        quote_line = f"\n<code>{quote}</code>" if quote else ""
        lines.append(f"• <code>{path}</code>\n{detail}{quote_line}")
    lines.extend([
        "",
        f"🛠 <b>Предложенное изменение</b>\n{_escape(_clip(recommendation.get('change'), 560))}",
        "",
        f"🧪 <b>Проверка</b>\n{_escape(_clip(recommendation.get('verification'), 250))}",
    ])
    confidence = recommendation.get("confidence")
    if isinstance(confidence, (int, float)):
        lines.append(f"\nПервичная уверенность: {round(max(0, min(1, confidence)) * 100)}%")

    review = item.get("review") or {}
    verdict = str(review.get("verdict", "verify"))
    badge, label = VERDICT_LABELS.get(verdict, VERDICT_LABELS["verify"])
    lines.extend([
        "",
        f"🤖 <b>Независимая перепроверка ИИ: {badge} {label}</b>",
        _escape(_clip(review.get("reason", "Повторная оценка недоступна; требуется ручная проверка."), 340)),
    ])
    review_confidence = review.get("confidence")
    if isinstance(review_confidence, (int, float)):
        lines.append(f"Уверенность второго reviewer: {round(max(0, min(1, review_confidence)) * 100)}%")
    reviewer_model = review.get("model")
    if reviewer_model:
        lines.append(f"Reviewer: <code>{_escape(reviewer_model)}</code>")
    audit_model = item.get("audit_model")
    if audit_model:
        lines.append(f"Первичная модель: <code>{_escape(audit_model)}</code>")
    return "\n".join(lines)[:3900]


def format_review_summary(report: dict[str, Any]) -> str:
    counts = review_counts(report)
    items = report_items(report)
    lines = [
        "🤖 <b>Итоговая перепроверка ИИ</b>",
        "",
        _escape(report.get("overall_summary", "Итоговая сводка не получена.")),
        "",
        f"✅ Стоит применить: <b>{counts['apply']}</b>",
        f"🟡 Проверить вручную: <b>{counts['verify']}</b>",
        f"🚫 Вероятные false positives: <b>{counts['reject']}</b>",
        "",
    ]
    for verdict, title in (
        ("apply", "✅ Кандидаты на исправление"),
        ("verify", "🟡 Сначала проверить"),
        ("reject", "🚫 Скорее отклонить"),
    ):
        matching = [
            item for item in items
            if isinstance(item.get("review"), dict)
            and (item.get("review") or {}).get("verdict", "verify") == verdict
        ]
        if not matching:
            continue
        names = [str(item.get("repository", "")) for item in matching[:5]]
        extra = len(matching) - len(names)
        lines.append(f"<b>{title}</b>")
        lines.append(", ".join(_escape(name) for name in names) + (f" и ещё {extra}" if extra else ""))
        lines.append("")
    if report.get("review_summary_model"):
        lines.append(f"Сводка: <code>{_escape(report['review_summary_model'])}</code>")
    lines.append("Это рекомендация второго ИИ, а не автоматическое разрешение на изменение. При запуске кодер повторно проверит исходники и откроет PR без слияния.")
    return "\n".join(lines)[:3900]
