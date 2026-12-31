from __future__ import annotations

import json
import unittest

from scripts.audit_quality import (
    build_compact_file_tree,
    compact_gitdiagram_summary,
    extract_source_excerpt,
    gitdiagram_candidate_paths,
    is_safe_source_path,
    parse_selected_source_paths,
    select_file_index_paths,
    select_source_paths,
    validate_recommendation,
    normalize_source_quote,
    source_quote_matches,
    review_decision_is_actionable,
    SEMANTIC_REVIEW_RULES,
)


class SemanticReviewPromptTests(unittest.TestCase):
    def test_review_rules_require_call_chain_and_runtime_semantics(self) -> None:
        self.assertIn("само по себе НЕ доказывает необработанное исключение", SEMANTIC_REVIEW_RULES)
        self.assertIn("Promise.allSettled", SEMANTIC_REVIEW_RULES)
        self.assertIn("bash -e {0}", SEMANTIC_REVIEW_RULES)
        self.assertIn("continue-on-error", SEMANTIC_REVIEW_RULES)
        self.assertIn("response.ok/status", SEMANTIC_REVIEW_RULES)

    def test_review_rules_require_evidence_for_user_visible_claims(self) -> None:
        self.assertIn("source_files", SEMANTIC_REVIEW_RULES)
        self.assertIn("Уверенность выше 0.85", SEMANTIC_REVIEW_RULES)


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


    def test_compact_tree_contains_nested_source_paths_and_excludes_unsafe_files(self) -> None:
        paths = [
            "README.md",
            ".env.example",
            "node_modules/pkg/index.js",
            "src/main.ts",
            "src/api/routes.ts",
            "tests/test_routes.py",
            "package.json",
        ]
        tree = build_compact_file_tree(paths, max_paths=20)
        self.assertIn("src/", tree)
        self.assertIn("routes.ts", tree)
        self.assertIn("test_routes.py", tree)
        self.assertNotIn("README.md", tree)
        self.assertNotIn(".env.example", tree)
        self.assertNotIn("node_modules", tree)

    def test_gitdiagram_paths_are_hints_only_when_exactly_in_live_tree(self) -> None:
        live_paths = [
            "src/main.ts",
            "src/api/routes.ts",
            "tests/test_routes.py",
            ".env.example",
        ]
        markdown = (
            "Overview mentions src/api/routes.ts before src/main.ts. "
            "It also mentions src/not-real.ts and .env.example."
        )
        result = gitdiagram_candidate_paths(markdown, live_paths)
        self.assertEqual(result, ["src/api/routes.ts", "src/main.ts"])

    def test_gitdiagram_summary_drops_mermaid_graph(self) -> None:
        ticks = chr(96) * 3
        markdown = (
            "# repo architecture\n## Overview\nSmall service overview.\n"
            "## Diagram\n" + ticks + "mermaid\nflowchart TD\nA-->B\n" + ticks + "\n"
            "## Components\n- src/main.py"
        )
        result = compact_gitdiagram_summary(markdown, max_chars=1000)
        self.assertIn("Small service overview", result)
        self.assertIn("src/main.py", result)
        self.assertNotIn("flowchart TD", result)
        self.assertNotIn("A-->B", result)

    def test_model_file_selection_is_limited_to_safe_live_paths(self) -> None:
        allowed = {"src/main.ts", "src/api.ts", "tests/api.test.ts"}
        raw = json.dumps({
            "paths": [
                "src/api.ts",
                "../.env",
                "missing.ts",
                "src/api.ts",
                "tests/api.test.ts",
                "src/main.ts",
            ]
        })
        result = parse_selected_source_paths(raw, allowed, max_files=2)
        self.assertEqual(result, ["src/api.ts", "tests/api.test.ts"])

    def test_file_index_prioritizes_gitdiagram_hints(self) -> None:
        paths = [
            "src/main.ts",
            "src/feature.ts",
            "src/other.ts",
            "tests/feature.test.ts",
        ]
        result = select_file_index_paths(
            paths,
            preferred_paths=["src/feature.ts", "tests/feature.test.ts"],
            max_paths=3,
        )
        self.assertEqual(result[:2], ["src/feature.ts", "tests/feature.test.ts"])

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
                    "quote": "function finishWeek(){ state.week += 1; }",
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
        recommendation, reason = validate_recommendation(
            raw,
            {"src/game.js"},
            source_files={"src/game.js": "00001 | function finishWeek(){ state.week += 1; }"},
        )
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

    def test_rejects_evidence_quote_not_present_in_source(self) -> None:
        payload = self.valid_payload()
        payload["evidence"][0]["quote"] = "response.ok is checked before JSON parsing"
        recommendation, reason = validate_recommendation(
            json.dumps(payload, ensure_ascii=False),
            {"src/game.js"},
            source_files={"src/game.js": "00001 | function finishWeek(){ state.week += 1; }"},
        )
        self.assertIsNone(recommendation)
        self.assertIn("quote", reason)

    def test_source_quote_matching_ignores_excerpt_line_number_prefixes(self) -> None:
        self.assertTrue(source_quote_matches(
            "function finishWeek(){ state.week += 1; }",
            "00001 | function finishWeek(){ state.week += 1; }",
        ))
        self.assertEqual(normalize_source_quote("00002 | if (!response.ok) throw error;"), "if (!response.ok) throw error;")

    def test_only_high_confidence_missing_protection_is_actionable(self) -> None:
        self.assertTrue(review_decision_is_actionable({
            "verdict": "apply", "source_check": "missing_confirmed", "confidence": 0.91
        }))
        self.assertFalse(review_decision_is_actionable({
            "verdict": "apply", "source_check": "missing_confirmed", "confidence": 0.84
        }))
        self.assertFalse(review_decision_is_actionable({
            "verdict": "apply", "source_check": "already_present", "confidence": 0.99
        }))
        self.assertFalse(review_decision_is_actionable({
            "verdict": "verify", "source_check": "missing_confirmed", "confidence": 0.99
        }))

if __name__ == "__main__":
    unittest.main()
