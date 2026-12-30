from __future__ import annotations

import unittest
from types import SimpleNamespace

from scripts.telegram_security import is_authorized_private_update


def message_update(user_id: int, chat_type: str = "private"):
    return SimpleNamespace(
        message=SimpleNamespace(
            from_user=SimpleNamespace(id=user_id),
            chat=SimpleNamespace(type=chat_type),
        )
    )


def callback_update(user_id: int, chat_type: str = "private"):
    return SimpleNamespace(
        callback_query=SimpleNamespace(
            from_user=SimpleNamespace(id=user_id),
            message=SimpleNamespace(chat=SimpleNamespace(type=chat_type)),
        )
    )


class TelegramSecurityTests(unittest.TestCase):
    def test_allowed_user_in_private_chat(self) -> None:
        self.assertTrue(is_authorized_private_update(message_update(123), {123}))

    def test_other_user_is_denied(self) -> None:
        self.assertFalse(is_authorized_private_update(message_update(456), {123}))

    def test_allowlist_is_fail_closed_when_empty(self) -> None:
        self.assertFalse(is_authorized_private_update(message_update(123), set()))

    def test_allowed_user_in_group_is_denied(self) -> None:
        self.assertFalse(is_authorized_private_update(message_update(123, "group"), {123}))

    def test_callback_query_is_checked_too(self) -> None:
        self.assertTrue(is_authorized_private_update(callback_update(123), {123}))
        self.assertFalse(is_authorized_private_update(callback_update(456), {123}))

    def test_enum_chat_type_value_is_supported(self) -> None:
        enum_like = SimpleNamespace(value="private")
        update = SimpleNamespace(message=SimpleNamespace(
            from_user=SimpleNamespace(id=123),
            chat=SimpleNamespace(type=enum_like),
        ))
        self.assertTrue(is_authorized_private_update(update, {123}))

    def test_unknown_update_type_is_denied(self) -> None:
        self.assertFalse(is_authorized_private_update(SimpleNamespace(), {123}))


if __name__ == "__main__":
    unittest.main()
