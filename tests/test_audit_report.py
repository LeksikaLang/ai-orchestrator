from __future__ import annotations

import unittest

from scripts.audit_report import (
    format_report_detail,
    format_report_page,
    format_review_summary,
    report_page_count,
    report_page_items,
    review_counts,
    is_actionable_report_item,
)


def make_report(count: int = 10):
    items = []
    for index in range(count):
        items.append({
            "repository": f"owner/repo-{index}",
            "status": "recommendation",
            "recommendation": {
                "title": f"Potential issue {index}",
                "problem": "A concrete problem is visible in the source and needs attention.",
                "evidence": [{
                    "path": "src/main.py",
                    "detail": "The relevant branch omits cleanup after the operation fails.",
                }],
                "change": f"Add a cleanup path for resource {index} when the operation fails.",
                "verification": "Run the focused unit test with a simulated failure.",
                "confidence": 0.86,
            },
            "review": {
                "verdict": ("apply", "verify", "reject")[index % 3],
                "reason": "The second reviewer compared the claim with the supplied source excerpt.",
                "source_check": ("missing_confirmed", "insufficient_evidence", "already_present")[index % 3],
                "confidence": 0.9 if index % 3 == 0 else 0.8,
                "model": "review-model",
            },
            "audit_model": "audit-model",
        })
    return {
        "run_id": "52700000000",
        "checked_repositories": count,
        "recommendation_count": count,
        "skipped_count": 0,
        "error_count": 0,
        "review_counts": {"apply": 0, "verify": 0, "reject": 0},
        "overall_summary": "Several changes have direct evidence; ambiguous cases should be checked before any patch is accepted.",
        "review_summary_model": "review-model",
        "items": items,
    }


class AuditReportFormattingTests(unittest.TestCase):
    def test_report_is_paginated_without_losing_items(self):
        report = make_report(19)
        self.assertEqual(report_page_count(report), 3)
        self.assertEqual(len(report_page_items(report, 0)), 8)
        self.assertEqual(len(report_page_items(report, 2)), 3)
        self.assertEqual(report_page_items(report, 2)[0][0], 16)

    def test_summary_is_compact_and_shows_ai_verdict_counts(self):
        report = make_report(10)
        text = format_report_page(report, 0)
        self.assertIn("Финальный отчёт аудита", text)
        self.assertIn("Проверено:", text)
        self.assertIn("🟡", text)
        self.assertIn("owner/repo-0", text)
        self.assertLess(len(text), 4096)
        self.assertNotIn("repo-8", text)

    def test_detail_contains_original_audit_and_independent_review(self):
        report = make_report(1)
        text = format_report_detail(report, 0)
        self.assertIn("Проблема", text)
        self.assertIn("src/main.py", text)
        self.assertIn("Предложенное изменение", text)
        self.assertIn("Независимая перепроверка ИИ", text)
        self.assertIn("Уверенность второго reviewer", text)

    def test_html_is_escaped_in_report_fields(self):
        report = make_report(1)
        report["items"][0]["repository"] = "owner/<script>alert(1)</script>"
        report["items"][0]["recommendation"]["title"] = "<b>not html</b>"
        text = format_report_page(report, 0)
        detail = format_report_detail(report, 0)
        self.assertNotIn("<script>", text)
        self.assertNotIn("<b>not html</b>", detail)
        self.assertIn("&lt;script&gt;", text)

    def test_review_counts_are_derived_from_items(self):
        report = make_report(3)
        self.assertEqual(review_counts(report), {"apply": 1, "verify": 1, "reject": 1})
        summary = format_review_summary(report)
        self.assertIn("Кандидаты на исправление", summary)
        self.assertIn("Сначала проверить", summary)
        self.assertIn("Скорее отклонить", summary)

    def test_skipped_and_failed_repositories_remain_visible(self):
        report = make_report(0)
        report["items"] = [
            {"repository": "owner/skipped", "status": "skipped", "reason": "no safe source files"},
            {"repository": "owner/failed", "status": "error", "reason": "provider unavailable"},
        ]
        report["checked_repositories"] = 2
        text = format_report_page(report, 0)
        self.assertIn("owner/skipped", text)
        self.assertIn("owner/failed", text)
        self.assertIn("no safe source files", format_report_detail(report, 0))
        self.assertIn("provider unavailable", format_report_detail(report, 1))

    def test_only_independently_confirmed_high_confidence_items_are_actionable(self):
        report = make_report(3)
        items = report["items"]
        self.assertTrue(is_actionable_report_item(items[0]))
        self.assertFalse(is_actionable_report_item(items[1]))
        self.assertFalse(is_actionable_report_item(items[2]))

    def test_report_distinguishes_withheld_and_rejected_findings(self):
        report = make_report(2)
        report["items"][0]["status"] = "needs_review"
        report["items"][0]["reason"] = "Контекст вызова не представлен."
        report["items"][1]["status"] = "rejected"
        report["items"][1]["reason"] = "Проверка уже есть в коде."
        text = format_report_page(report, 0)
        self.assertIn("вручную", text)
        self.assertIn("отклонено", text)
        self.assertIn("Контекст вызова не представлен.", text)
        self.assertIn("Проверка уже есть в коде.", text)

if __name__ == "__main__":
    unittest.main()
