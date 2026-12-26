"""Private Telegram approval bot. Run locally or on a trusted always-on host."""

from __future__ import annotations

import asyncio
import os
import re
from html import escape

import requests
from aiogram import Bot, Dispatcher, F
from aiogram.enums import ParseMode
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import CallbackQuery, Message
from dotenv import load_dotenv

load_dotenv()

TG_TOKEN = os.environ["TG_BOT_TOKEN"]
GH_PAT = os.environ["GH_PAT"]
TG_CHAT_ID = os.environ.get("TG_CHAT_ID", "").strip()
ORCHESTRATOR_REPO = os.environ.get("ORCHESTRATOR_REPO", "leksikalang/ai-orchestrator").strip()
ORG_NAME = os.environ.get("ORG_NAME", "leksikalang").strip().lower()
API_URL = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
ALLOWED_USER_IDS = {
    int(value.strip())
    for value in os.environ.get("TELEGRAM_ALLOWED_USER_IDS", "").split(",")
    if value.strip().isdigit()
}

if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", ORCHESTRATOR_REPO):
    raise RuntimeError("ORCHESTRATOR_REPO must look like owner/repository")

bot = Bot(token=TG_TOKEN)
dp = Dispatcher(storage=MemoryStorage())


class EditPromptState(StatesGroup):
    waiting_for_instruction = State()


def allowed(user_id: int | None) -> bool:
    return user_id is not None and user_id in ALLOWED_USER_IDS


def parse_card(text: str) -> tuple[str, str]:
    match = re.search(r"^📦\s*Repo:\s*([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)\s*$", text, re.MULTILINE)
    if not match:
        raise ValueError("Не удалось определить репозиторий из карточки аудита.")
    repository = match.group(1)
    owner, _name = repository.split("/", 1)
    if owner.lower() != ORG_NAME:
        raise ValueError(f"Разрешены только репозитории организации {ORG_NAME}.")
    marker = "🧠 Аудит Gemini:"
    audit = text.split(marker, 1)[1].split("\n\nВыберите действие", 1)[0].strip() if marker in text else ""
    return repository, audit


def dispatch_fix(repository: str, prompt: str) -> int:
    owner, _name = repository.split("/", 1)
    if owner.lower() != ORG_NAME:
        raise ValueError("Target repository is outside the configured organization")
    response = requests.post(
        f"{API_URL}/repos/{ORCHESTRATOR_REPO}/dispatches",
        headers={
            "Authorization": f"Bearer {GH_PAT}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        json={
            "event_type": "apply_fix",
            "client_payload": {"repo": repository, "prompt": prompt[:12000]},
        },
        timeout=30,
    )
    return response.status_code


@dp.message(F.text == "/start")
async def start(message: Message) -> None:
    await message.answer(
        "Оркестратор подключён. Нажимайте кнопки в карточках аудита, которые приходят из GitHub Actions.\n"
        "Команда /id покажет ваш Telegram user ID и chat ID."
    )


@dp.message(F.text == "/id")
async def show_ids(message: Message) -> None:
    user_id = message.from_user.id if message.from_user else "unknown"
    chat_id = message.chat.id
    await message.answer(f"Telegram user ID: <code>{user_id}</code>\nChat ID: <code>{chat_id}</code>", parse_mode=ParseMode.HTML)


@dp.callback_query(F.data.in_({"run", "reject", "custom"}))
async def handle_card_action(callback: CallbackQuery, state: FSMContext) -> None:
    user_id = callback.from_user.id if callback.from_user else None
    if not allowed(user_id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    message = callback.message
    if not isinstance(message, Message) or not message.text:
        await callback.answer("Карточка недоступна", show_alert=True)
        return
    try:
        repository, audit = parse_card(message.text)
    except ValueError as exc:
        await callback.answer(str(exc), show_alert=True)
        return

    if callback.data == "reject":
        await message.edit_reply_markup(reply_markup=None)
        await message.answer(f"❌ Отклонено: <code>{escape(repository)}</code>", parse_mode=ParseMode.HTML)
        await callback.answer("Отклонено")
        return

    if callback.data == "custom":
        await state.set_state(EditPromptState.waiting_for_instruction)
        await state.update_data(repository=repository, audit=audit)
        await message.answer(
            f"✏️ Напишите задачу для <code>{escape(repository)}</code>.\n"
            "Она будет добавлена к результату аудита и отправлена на выполнение.",
            parse_mode=ParseMode.HTML,
        )
        await callback.answer()
        return

    prompt = (
        "Изучи репозиторий и реализуй одну конкретную доработку по результату аудита.\n\n"
        f"Результат аудита:\n{audit}\n\n"
        "Сделай минимальное законченное изменение, проверь затронутую функциональность и открой PR."
    )
    status = dispatch_fix(repository, prompt)
    if status == 204:
        await message.edit_reply_markup(reply_markup=None)
        await message.answer(
            f"⏳ Задание для <code>{escape(repository)}</code> передано в GitHub Actions.\n"
            "После выполнения будет открыт Pull Request; слияние остаётся за вами.",
            parse_mode=ParseMode.HTML,
        )
        await callback.answer("GitHub Actions запущен")
    else:
        await callback.answer(f"GitHub API вернул HTTP {status}", show_alert=True)


@dp.message(EditPromptState.waiting_for_instruction)
async def handle_custom_instruction(message: Message, state: FSMContext) -> None:
    if not allowed(message.from_user.id if message.from_user else None):
        return
    instruction = (message.text or "").strip()
    if len(instruction) < 4:
        await message.answer("Добавьте более подробную инструкцию (минимум 4 символа).")
        return
    if len(instruction) > 10000:
        await message.answer("Инструкция слишком длинная: максимум 10 000 символов.")
        return

    data = await state.get_data()
    repository = data.get("repository", "")
    audit = data.get("audit", "")
    await state.clear()
    prompt = (
        "Изучи репозиторий и сначала учти результат аудита, затем выполни дополнительные указания.\n\n"
        f"Результат аудита:\n{audit}\n\n"
        f"Дополнительные указания владельца (приоритетны, если не конфликтуют с безопасностью):\n{instruction}\n\n"
        "Сделай минимальное законченное изменение, проверь его и открой Pull Request."
    )
    try:
        status = dispatch_fix(repository, prompt)
    except Exception as exc:  # noqa: BLE001
        await message.answer(f"Не удалось отправить задачу: {escape(str(exc))}", parse_mode=ParseMode.HTML)
        return
    if status == 204:
        await message.answer(
            f"✅ Задача для <code>{escape(repository)}</code> передана в GitHub Actions. Ожидайте PR.",
            parse_mode=ParseMode.HTML,
        )
    else:
        await message.answer(f"⚠️ GitHub API вернул HTTP {status}.")


async def main() -> None:
    print("Telegram approval bot is polling…", flush=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
