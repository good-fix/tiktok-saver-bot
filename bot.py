import asyncio
import json
import logging
import os
import re
import shutil
import time
from pathlib import Path

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.filters import Command, CommandStart
from aiogram.types import FSInputFile, InlineKeyboardMarkup, Message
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
DEFAULT_LANG = "ru"

QUALITY_LABELS = {
    "ru": {"360": "360p", "720": "720p", "1080": "1080p", "best": "Максимум"},
    "en": {"360": "360p", "720": "720p", "1080": "1080p", "best": "Best"},
}

TEXTS = {
    "ru": {
        "choose_lang": "Выбери язык / Choose language",
        "start": (
            "Привет. Кинь ссылку на видео из TikTok — пришлю файл.\n\n"
            "Для доступа нужна подписка на {channel}.\n"
            "Лимиты: до {minutes} минут и 50 МБ.\n"
            "Работает с обычными и короткими ссылками (vm.tiktok.com).\n\n"
            "Сменить язык: /lang"
        ),
        "not_link": "Это не похоже на ссылку TikTok.\nПример: https://www.tiktok.com/@user/video/1234567890",
        "sub_prompt": "Чтобы скачивать видео, подпишись на канал {channel}.\nПосле подписки нажми «Я подписался».",
        "btn_open": "Открыть канал",
        "btn_check": "Я подписался",
        "cant_check": "Не могу проверить подписку: бот не администратор канала {channel}. Напиши админу проекта.",
        "cant_check_short": "Не могу проверить подписку. Напиши админу проекта.",
        "sub_not_found": "Подписка не найдена. Подпишись и нажми ещё раз.",
        "sub_ok": "Подписка подтверждена",
        "choose_quality": "Выбери качество:",
        "starting": "Скачиваю {label}…",
        "downloading": "Скачиваю {label}… {pct}% · {done}/{total} МБ",
        "sending": "Отправляю… (крупный файл может идти долго)",
        "too_big": "Видео больше 50 МБ — Телеграм не пропустит.",
        "too_long": "Видео длиннее {minutes} минут — такое не качаю.",
        "no_file": "Не скачалось: скорее всего видео слишком большое или недоступно.",
        "download_fail": "Не вышло скачать. Видео приватное, удалено или TikTok снова поменял разметку.",
        "generic_error": "Что-то сломалось. Попробуй позже.",
        "send_text": "Пришли ссылку текстом.",
        "link_expired": "Ссылка устарела, отправь её заново.",
        "already_downloading": "У тебя уже качается видео, подожди.",
        "too_many": "Сейчас много загрузок, попробуй через минуту.",
    },
    "en": {
        "choose_lang": "Выбери язык / Choose language",
        "start": (
            "Hi. Send me a TikTok link — I'll send the video back.\n\n"
            "Access requires a subscription to {channel}.\n"
            "Limits: up to {minutes} min and 50 MB.\n"
            "Works with regular and short links (vm.tiktok.com).\n\n"
            "Change language: /lang"
        ),
        "not_link": "That doesn't look like a TikTok link.\nExample: https://www.tiktok.com/@user/video/1234567890",
        "sub_prompt": "To download videos, subscribe to {channel}.\nAfter subscribing, tap \"I subscribed\".",
        "btn_open": "Open channel",
        "btn_check": "I subscribed",
        "cant_check": "Can't verify subscription: the bot is not an admin of {channel}. Contact the project admin.",
        "cant_check_short": "Can't verify subscription. Contact the project admin.",
        "sub_not_found": "Subscription not found. Subscribe and try again.",
        "sub_ok": "Subscription confirmed",
        "choose_quality": "Choose quality:",
        "starting": "Downloading {label}…",
        "downloading": "Downloading {label}… {pct}% · {done}/{total} MB",
        "sending": "Sending… (a large file may take a while)",
        "too_big": "Video is larger than 50 MB — Telegram won't accept it.",
        "too_long": "Video is longer than {minutes} min — I don't download those.",
        "no_file": "Couldn't download: the video is probably too large or unavailable.",
        "download_fail": "Download failed. The video is private, deleted, or TikTok changed its layout again.",
        "generic_error": "Something broke. Try again later.",
        "send_text": "Send the link as text.",
        "link_expired": "The link expired, send it again.",
        "already_downloading": "You already have a download in progress, wait.",
        "too_many": "Too many downloads right now, try again in a minute.",
    },
}

DATA_FILE = Path("data") / "users.json"


def load_langs() -> dict[int, str]:
    if not DATA_FILE.exists():
        return {}
    try:
        raw = json.loads(DATA_FILE.read_text("utf-8"))
        return {int(k): v for k, v in raw.items() if v in TEXTS}
    except Exception:
        log.warning("users.json is broken, starting with an empty language map")
        return {}


def save_langs() -> None:
    DATA_FILE.parent.mkdir(exist_ok=True)
    DATA_FILE.write_text(
        json.dumps({str(k): v for k, v in langs.items()}, ensure_ascii=False),
        "utf-8",
    )


langs = load_langs()
pending_link: dict[int, str] = {}
active_users: set[int] = set()
active_total = 0

bot = Bot(TOKEN, default=DefaultBotProperties(parse_mode=None))
dp = Dispatcher()


def t(user_id: int, key: str, **kwargs) -> str:
    lang = langs.get(user_id, DEFAULT_LANG)
    template = TEXTS.get(lang, TEXTS[DEFAULT_LANG])[key]
    return template.format(**kwargs) if kwargs else template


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


def lang_keyboard() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="Русский", callback_data="lang:ru")
    kb.button(text="English", callback_data="lang:en")
    kb.adjust(2)
    return kb.as_markup()


def subscribe_keyboard(lang: str) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text=TEXTS[lang]["btn_open"], url=CHANNEL_URL)
    kb.button(text=TEXTS[lang]["btn_check"], callback_data="check")
    kb.adjust(1, 1)
    return kb.as_markup()


def quality_keyboard(lang: str) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for key, label in QUALITY_LABELS[lang].items():
        kb.button(text=label, callback_data=f"q:{key}")
    kb.adjust(2, 2)
    return kb.as_markup()


@dp.message(CommandStart())
async def on_start(message: Message) -> None:
    await message.answer(TEXTS[DEFAULT_LANG]["choose_lang"], reply_markup=lang_keyboard())


@dp.message(Command("lang"))
async def on_lang_command(message: Message) -> None:
    await message.answer(t(message.from_user.id, "choose_lang"), reply_markup=lang_keyboard())


@dp.callback_query(F.data.startswith("lang:"))
async def on_lang_picked(cb) -> None:
    lang = cb.data.split(":", 1)[1]
    if lang not in TEXTS:
        lang = DEFAULT_LANG

    user_id = cb.from_user.id
    langs[user_id] = lang
    save_langs()

    await cb.message.edit_text(
        t(user_id, "start", channel=CHANNEL, minutes=MAX_DURATION_SECONDS // 60)
    )
    await cb.answer()


@dp.message(F.text)
async def on_text(message: Message) -> None:
    user_id = message.from_user.id
    if user_id not in langs:
        await message.reply(TEXTS[DEFAULT_LANG]["choose_lang"], reply_markup=lang_keyboard())
        return

    match = LINK_RE.search(message.text or "")
    if not match:
        await message.reply(t(user_id, "not_link"))
        return

    pending_link[user_id] = match.group(0).rstrip(".,)")

    sub = await is_subscribed(user_id)
    if sub is None:
        await message.reply(t(user_id, "cant_check", channel=CHANNEL))
        return
    if not sub:
        await message.reply(
            t(user_id, "sub_prompt", channel=CHANNEL),
            reply_markup=subscribe_keyboard(langs[user_id]),
        )
        return

    await message.reply(
        t(user_id, "choose_quality"), reply_markup=quality_keyboard(langs[user_id])
    )


@dp.callback_query(F.data == "check")
async def on_check(cb) -> None:
    user_id = cb.from_user.id
    if user_id not in pending_link:
        await cb.answer(t(user_id, "link_expired"), show_alert=True)
        return

    sub = await is_subscribed(user_id)
    if sub is None:
        await cb.answer(t(user_id, "cant_check_short"), show_alert=True)
        return
    if not sub:
        await cb.answer(t(user_id, "sub_not_found"), show_alert=True)
        return

    await cb.message.edit_text(
        t(user_id, "choose_quality"), reply_markup=quality_keyboard(langs[user_id])
    )
    await cb.answer(t(user_id, "sub_ok"))


@dp.callback_query(F.data.startswith("q:"))
async def on_quality(cb) -> None:
    global active_total

    quality = cb.data.split(":", 1)[1]
    user_id = cb.from_user.id
    lang = langs.get(user_id, DEFAULT_LANG)

    if user_id in active_users:
        await cb.answer(t(user_id, "already_downloading"), show_alert=True)
        return
    if active_total >= MAX_ACTIVE:
        await cb.answer(t(user_id, "too_many"), show_alert=True)
        return

    url = pending_link.pop(user_id, None)
    if not url:
        await cb.answer(t(user_id, "link_expired"), show_alert=True)
        return

    await cb.answer()
    label = QUALITY_LABELS[lang].get(quality, quality)
    status = await cb.message.edit_text(t(user_id, "starting", label=label))

    active_users.add(user_id)
    active_total += 1
    video = None

    loop = asyncio.get_running_loop()
    state = {"t": 0.0, "done": False}

    def on_progress(d) -> None:
        if state["done"]:
            return
        total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
        got = d.get("downloaded_bytes") or 0
        if not total:
            return
        now = time.monotonic()
        if now - state["t"] < 2:
            return
        state["t"] = now
        pct = min(100, int(got * 100 / total))
        text = t(
            user_id,
            "downloading",
            label=label,
            pct=pct,
            done=got // 1048576,
            total=total // 1048576,
        )
        asyncio.run_coroutine_threadsafe(safe_edit(status, text), loop)

    try:
        video = await asyncio.to_thread(download_video, url, quality, on_progress)

        if video.stat().st_size > MAX_SIZE:
            state["done"] = True
            await safe_edit(status, t(user_id, "too_big"))
            return

        state["done"] = True
        await safe_edit(status, t(user_id, "sending"))
        await cb.message.answer_video(FSInputFile(video))
        await status.delete()
    except DownloadError as exc:
        state["done"] = True
        text = str(exc)
        if "TOO_LONG" in text:
            await safe_edit(status, t(user_id, "too_long", minutes=MAX_DURATION_SECONDS // 60))
        elif "NO_FILE" in text:
            await safe_edit(status, t(user_id, "no_file"))
        else:
            log.warning("download failed %s: %s", url, text)
            await safe_edit(status, t(user_id, "download_fail"))
    except Exception:
        state["done"] = True
        log.exception("unexpected error while handling %s", url)
        await safe_edit(status, t(user_id, "generic_error"))
    finally:
        active_users.discard(user_id)
        active_total -= 1
        if video is not None:
            shutil.rmtree(video.parent, ignore_errors=True)


@dp.message()
async def on_other(message: Message) -> None:
    await message.reply(t(message.from_user.id, "send_text"))


async def main() -> None:
    log.info("bot started, channel=%s", CHANNEL)
    await dp.start_polling(bot)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        pass
