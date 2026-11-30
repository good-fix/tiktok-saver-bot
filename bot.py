import asyncio
import logging
import os
import re
import shutil
import time

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.filters import CommandStart
from aiogram.types import (
    FSInputFile,
    InlineKeyboardMarkup,
    Message,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder
from dotenv import load_dotenv

from tiktok import MAX_DURATION_SECONDS, DownloadError, download_video

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("bot")

TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHANNEL = os.getenv("CHANNEL", "@goodprojectfix").strip()

if not TOKEN:
    raise SystemExit("BOT_TOKEN не задан: скопируй .env.example в .env и вставь токен от @BotFather")

CHANNEL_URL = "https://t.me/" + CHANNEL.lstrip("@")
LINK_RE = re.compile(r"https?://(?:www\.|vm\.|vt\.)?tiktok\.com/[^\s]+", re.IGNORECASE)
MAX_SIZE = 50 * 1024 * 1024
MAX_ACTIVE = 2
SUB_STATUSES = {"creator", "administrator", "member"}

QUALITY_LABELS = {
    "360": "360p",
    "720": "720p",
    "1080": "1080p",
    "best": "Максимум",
}

pending_link: dict[int, str] = {}
active_users: set[int] = set()
active_total = 0

bot = Bot(TOKEN, default=DefaultBotProperties(parse_mode=None))
dp = Dispatcher()


async def safe_edit(message: Message | None, text: str) -> None:
    if message is None:
        return
    try:
        await message.edit_text(text)
    except TelegramRetryAfter:
        pass
    except TelegramBadRequest:
        pass


async def is_subscribed(user_id: int) -> bool | None:
    try:
        member = await bot.get_chat_member(CHANNEL, user_id)
    except TelegramBadRequest as exc:
        log.warning("get_chat_member failed for %s: %s", user_id, exc.message)
        return None

    if member.status == "restricted":
        return bool(getattr(member, "is_member", False))
    return member.status in SUB_STATUSES


def subscribe_keyboard() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="Открыть канал", url=CHANNEL_URL)
    kb.button(text="Я подписался", callback_data="check")
    kb.adjust(1, 1)
    return kb.as_markup()


def quality_keyboard() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for key, label in QUALITY_LABELS.items():
        kb.button(text=label, callback_data=f"q:{key}")
    kb.adjust(2, 2)
    return kb.as_markup()


def subscribe_prompt() -> str:
    return (
        f"Чтобы скачивать видео, подпишись на канал {CHANNEL}.\n"
        "После подписки нажми «Я подписался»."
    )


@dp.message(CommandStart())
async def on_start(message: Message) -> None:
    await message.answer(
        "Привет. Кинь ссылку на видео из TikTok — пришлю файл.\n\n"
        f"Для доступа нужна подписка на {CHANNEL}.\n"
        f"Лимиты: до {MAX_DURATION_SECONDS // 60} минут и 50 МБ.\n"
        "Работает с обычными и короткими ссылками (vm.tiktok.com)."
    )


@dp.message(F.text)
async def on_text(message: Message) -> None:
    match = LINK_RE.search(message.text or "")
    if not match:
        await message.reply(
            "Это не похоже на ссылку TikTok.\n"
            "Пример: https://www.tiktok.com/@user/video/1234567890"
        )
        return

    user_id = message.from_user.id
    pending_link[user_id] = match.group(0).rstrip(".,)")

    sub = await is_subscribed(user_id)
    if sub is None:
        await message.reply(
            "Не могу проверить подписку: бот не администратор канала "
            f"{CHANNEL}. Напиши админу проекта."
        )
        return
    if not sub:
        await message.reply(subscribe_prompt(), reply_markup=subscribe_keyboard())
        return

    await message.reply("Выбери качество:", reply_markup=quality_keyboard())


@dp.callback_query(F.data == "check")
async def on_check(cb) -> None:
    user_id = cb.from_user.id
    if user_id not in pending_link:
        await cb.answer("Ссылка устарела, отправь её заново.", show_alert=True)
        return

    sub = await is_subscribed(user_id)
    if sub is None:
        await cb.answer("Не могу проверить подписку. Напиши админу проекта.", show_alert=True)
        return
    if not sub:
        await cb.answer("Подписка не найдена. Подпишись и нажми ещё раз.", show_alert=True)
        return

    await cb.message.edit_text("Выбери качество:", reply_markup=quality_keyboard())
    await cb.answer("Подписка подтверждена")


@dp.callback_query(F.data.startswith("q:"))
async def on_quality(cb) -> None:
    global active_total

    quality = cb.data.split(":", 1)[1]
    user_id = cb.from_user.id

    if user_id in active_users:
        await cb.answer("У тебя уже качается видео, подожди.", show_alert=True)
        return
    if active_total >= MAX_ACTIVE:
        await cb.answer("Сейчас много загрузок, попробуй через минуту.", show_alert=True)
        return

    url = pending_link.pop(user_id, None)
    if not url:
        await cb.answer("Ссылка устарела, отправь её заново.", show_alert=True)
        return

    await cb.answer()
    label = QUALITY_LABELS.get(quality, quality)
    status = await cb.message.edit_text(f"Скачиваю {label}…")

    active_users.add(user_id)
    active_total += 1
    video = None

    loop = asyncio.get_running_loop()
    last_edit = {"t": 0.0, "done": False}

    def on_progress(d) -> None:
        if last_edit["done"]:
            return
        total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
        got = d.get("downloaded_bytes") or 0
        if not total:
            return
        now = time.monotonic()
        if now - last_edit["t"] < 2:
            return
        last_edit["t"] = now
        pct = min(100, int(got * 100 / total))
        text = f"Скачиваю {label}… {pct}% · {got // 1048576}/{total // 1048576} МБ"
        asyncio.run_coroutine_threadsafe(safe_edit(status, text), loop)

    try:
        video = await asyncio.to_thread(download_video, url, quality, on_progress)

        if video.stat().st_size > MAX_SIZE:
            last_edit["done"] = True
            await safe_edit(status, "Видео больше 50 МБ — Телеграм не пропустит.")
            return

        last_edit["done"] = True
        await safe_edit(status, "Отправляю… (крупный файл может идти долго)")
        await cb.message.answer_video(FSInputFile(video))
        await status.delete()
    except DownloadError as exc:
        last_edit["done"] = True
        text = str(exc)
        if "TOO_LONG" in text:
            await safe_edit(status, f"Видео длиннее {MAX_DURATION_SECONDS // 60} минут — такое не качаю.")
        elif "NO_FILE" in text:
            await safe_edit(status, "Не скачалось: скорее всего видео слишком большое или недоступно.")
        else:
            log.warning("download failed %s: %s", url, text)
            await safe_edit(status, "Не вышло скачать. Видео приватное, удалено или TikTok снова поменял разметку.")
    except Exception:
        last_edit["done"] = True
        log.exception("unexpected error while handling %s", url)
        await safe_edit(status, "Что-то сломалось. Попробуй позже.")
    finally:
        active_users.discard(user_id)
        active_total -= 1
        if video is not None:
            shutil.rmtree(video.parent, ignore_errors=True)


@dp.message()
async def on_other(message: Message) -> None:
    await message.reply("Пришли ссылку текстом.")


async def main() -> None:
    log.info("bot started, channel=%s", CHANNEL)
    await dp.start_polling(bot)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        pass
