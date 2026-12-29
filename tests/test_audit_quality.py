from __future__ import annotations

import json
import unittest

from scripts.audit_quality import (
    extract_source_excerpt,
    is_safe_source_path,
    select_source_paths,
    validate_recommendation,
)


class SourceSelectionTests(unittest.TestCase):
    def test_secrets_generated_and_docs_are_excluded(self) -> None:
        self.assertFalse(is_safe_source_path(".env.example"))
        self.assertFalse(is_safe_source_path(".env.json"))
        self.assertFalse(is_safe_source_path("../src/game.js"))
        self.assertFalse(is_safe_source_path("config/private-key.pem"))
        self.assertFalse(is_safe_source_path("node_modules/app/index.js"))
        self.assertFalse(is_safe_source_path("README.md"))
        self.assertFalse(is_safe_source_path("package-lock.json"))
        self.assertTrue(is_safe_source_path("src/game.js"))
        self.assertTrue(is_safe_source_path("requirements.txt"))

    def test_selects_entrypoints_and_tests(self) -> None:
        selected = select_source_paths(
            [
                "README.md",
                "assets/logo.png",
                ".env.example",
                "package-lock.json",
                "index.html",
                "src/main.js",
                "tests/game.test.js",
                "node_modules/vendor.js",
            ],
            max_files=3,
        )
        self.assertEqual(len(selected), 3)
        self.assertIn("index.html", selected)
        self.assertIn("src/main.js", selected)
        self.assertIn("tests/game.test.js", selected)
        self.assertNotIn("README.md", selected)

    def test_html_excerpt_prefers_script_over_css(self) -> None:
        source = (
            "<html><head><style>body{color:red}</style></head>"
            "<body><h1>Dashboard</h1><script>\n"
            "function finishWeek(){ state.week += 1; }\n"
            "</script></body></html>"
        )
        excerpt = extract_source_excerpt("index.html", source)
        self.assertIn("finishWeek", excerpt)
        self.assertNotIn("body{color:red}", excerpt)

    def test_source_excerpt_redacts_token_literals(self) -> None:
        source = 'const apiKey = "ghp_abcdefghijklmnopqrstuvwxyz0123456789";'
        excerpt = extract_source_excerpt("src/config.js", source)
        self.assertNotIn("ghp_abcdefghijklmnopqrstuvwxyz0123456789", excerpt)
        self.assertIn("<redacted>", excerpt)


class RecommendationQualityTests(unittest.TestCase):
    def valid_payload(self) -> dict:
        return {
            "status": "recommendation",
            "title": "Защитить завершение недели от повторного начисления",
            "problem": (
                "Обработчик завершения недели изменяет баланс кампании, но не проверяет, "
                "что текущая неделя уже была обработана."
            ),
            "evidence": [
                {
                    "path": "src/game.js",
                    "detail": (
                        "Функция finishWeek увеличивает номер недели и списывает расходы "
                        "без проверки последнего обработанного номера."
                    ),
                }
            ],
            "change": (
                "Добавить проверку номера недели перед начислением и блокировать повторный "
                "вызов до завершения транзакции."
            ),
            "verification": (
                "Дважды быстро нажать завершение недели и убедиться, что баланс и номер недели "
                "изменились только один раз."
            ),
            "confidence": 0.91,
        }

    def test_accepts_complete_evidence_backed_recommendation(self) -> None:
        raw = json.dumps(self.valid_payload(), ensure_ascii=False)
        recommendation, reason = validate_recommendation(raw, {"src/game.js"})
        self.assertEqual(reason, "")
        self.assertIsNotNone(recommendation)
        self.assertEqual(recommendation["evidence"][0]["path"], "src/game.js")

    def test_rejects_truncated_generic_recommendation(self) -> None:
        payload = self.valid_payload()
        payload["title"] = "Добавьте в репозиторий базовый"
        raw = json.dumps(payload, ensure_ascii=False)
        recommendation, reason = validate_recommendation(raw, {"src/game.js"})
        self.assertIsNone(recommendation)
        self.assertTrue("generic" in reason or "incomplete" in reason)

    def test_rejects_unseen_evidence_path(self) -> None:
        payload = self.valid_payload()
        payload["evidence"][0]["path"] = "src/not-provided.js"
        recommendation, reason = validate_recommendation(
            json.dumps(payload, ensure_ascii=False),
            {"src/game.js"},
        )
        self.assertIsNone(recommendation)
        self.assertIn("was not supplied", reason)

    def test_rejects_low_confidence(self) -> None:
        payload = self.valid_payload()
        payload["confidence"] = 0.51
        recommendation, reason = validate_recommendation(
            json.dumps(payload, ensure_ascii=False),
            {"src/game.js"},
        )
        self.assertIsNone(recommendation)
        self.assertIn("confidence below threshold", reason)

    def test_accepts_explicit_skip_without_creating_card(self) -> None:
        recommendation, reason = validate_recommendation(
            '{"status":"skip","reason":"В исходниках не найдено подтверждаемой проблемы."}',
            {"src/game.js"},
        )
        self.assertIsNone(recommendation)
        self.assertTrue(reason.startswith("model skipped"))


if __name__ == "__main__":
    unittest.main()
