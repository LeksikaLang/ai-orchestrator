"""Fail-closed Telegram update authorization helpers."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any


def is_authorized_private_update(update: Any, allowed_user_ids: Iterable[int]) -> bool:
    """Allow only allowlisted users acting in a private bot chat.

    The check is intentionally performed against the raw Update, before routing,
    FSM state handling, commands, or callback handlers.
    """
    allowed = {int(user_id) for user_id in allowed_user_ids}
    if not allowed:
        return False

    candidates = (
        getattr(update, "message", None),
        getattr(update, "edited_message", None),
        getattr(update, "business_message", None),
        getattr(update, "edited_business_message", None),
        getattr(update, "callback_query", None),
        getattr(update, "inline_query", None),
        getattr(update, "chosen_inline_result", None),
    )
    for event in candidates:
        if event is None:
            continue
        user = getattr(event, "from_user", None)
        message = getattr(event, "message", None)
        chat = getattr(event, "chat", None)
        if chat is None and message is not None:
            chat = getattr(message, "chat", None)
        user_id = getattr(user, "id", None)
        chat_type = getattr(chat, "type", None)
        chat_type_value = getattr(chat_type, "value", chat_type)
        return user_id in allowed and chat_type_value == "private"
    return False
