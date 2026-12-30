from __future__ import annotations

import json
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from scripts import maintenance_ai
from scripts.maintenance_scheduler import latest_due_slot, repository_parts


class MaintenanceScheduleTests(unittest.TestCase):
    def test_hourly_schedule_is_accepted(self) -> None:
        answer = json.dumps({
            "cron": "0 * * * *",
            "timezone": "Europe/Helsinki",
            "description": "Каждый час",
        })
        with patch.object(maintenance_ai, "ask_model", return_value=answer):
            parsed = maintenance_ai.parse_schedule("каждый час")
        self.assertEqual(parsed["cron"], "0 * * * *")
        self.assertEqual(parsed["timezone"], "Europe/Helsinki")

    def test_schedule_faster_than_hour_is_rejected(self) -> None:
        answer = json.dumps({
            "cron": "*/30 * * * *",
            "timezone": "Europe/Helsinki",
            "description": "Каждые 30 минут",
        })
        with patch.object(maintenance_ai, "ask_model", return_value=answer):
            with self.assertRaisesRegex(ValueError, "раз в час"):
                maintenance_ai.parse_schedule("каждые 30 минут")

    def test_one_time_date_is_rejected_by_ai_error(self) -> None:
        answer = json.dumps({"error": "Поддерживаются только повторяющиеся расписания"})
        with patch.object(maintenance_ai, "ask_model", return_value=answer):
            with self.assertRaisesRegex(ValueError, "повторяющиеся"):
                maintenance_ai.parse_schedule("один раз 31 декабря")

    def test_scheduler_uses_selected_timezone(self) -> None:
        now = datetime(2026, 12, 30, 12, 40, tzinfo=timezone.utc)
        slot = latest_due_slot(
            {"cron": "17 * * * *", "timezone": "Europe/Helsinki"},
            now=now,
        )
        self.assertEqual(slot, "2026-12-30T14:17:00+02:00")

    def test_repository_name_is_parsed(self) -> None:
        self.assertEqual(repository_parts("zmlsaggg/AIMonster"), ("zmlsaggg", "AIMonster"))

    def test_invalid_repository_name_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            repository_parts("https://github.com/zmlsaggg/AIMonster")


class MaintenanceModelRetryTests(unittest.TestCase):
    def test_ask_model_uses_bounded_provider_retries(self) -> None:
        class Response:
            def json(self):
                return {"choices": [{"message": {"content": "Готовый промпт"}}]}

        with (
            patch.object(maintenance_ai, "API_KEY", "test-key"),
            patch.object(maintenance_ai, "BASE_URL", "https://provider.invalid/v1"),
            patch.object(maintenance_ai, "MODEL", "test-model"),
            patch.object(maintenance_ai, "post_with_retries", return_value=Response()) as retry,
        ):
            result = maintenance_ai.ask_model("system", "request")

        self.assertEqual(result, "Готовый промпт")
        retry.assert_called_once()
        args, kwargs = retry.call_args
        self.assertEqual(args, ("https://provider.invalid/v1/chat/completions",))
        self.assertEqual(kwargs["timeout"], (15, 60))
        self.assertEqual(kwargs["max_retries"], 2)
        self.assertEqual(kwargs["base_delay_seconds"], 3.0)
        self.assertEqual(kwargs["max_delay_seconds"], 15.0)
        self.assertEqual(kwargs["json_body"]["model"], "test-model")
        self.assertEqual(kwargs["json_body"]["messages"][1]["content"], "request")


if __name__ == "__main__":
    unittest.main()
