"""Small shared Telegram helpers: colour-coded buttons, privacy middleware, safe sends."""
import asyncio
import html
import logging
import time
from datetime import datetime, timedelta, timezone

from aiogram import Bot
from aiogram.client.default import Default
from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.exceptions import TelegramRetryAfter, TelegramAPIError
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

from config import ADMIN_ID, PROTECT_CONTENT

log = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))

# Colour code used everywhere (Telegram shows these as coloured inline buttons):
#   green  = go / positive / buy / join      blue = navigate / info
#   red    = cancel / delete / remove        none = neutral (Back etc.)
GREEN, BLUE, RED = "success", "primary", "danger"

esc = html.escape


def btn(text: str, cb: str | None = None, *, url: str | None = None,
        web_app: str | None = None, style: str | None = None) -> InlineKeyboardButton:
    kw: dict = {"text": text}
    if cb is not None:
        kw["callback_data"] = cb
    if url is not None:
        kw["url"] = url
    if web_app is not None:
        kw["web_app"] = WebAppInfo(url=web_app)
    if style is None:
        if cb in ("support:off","priv:yes") or (cb or "").startswith("gm:ban:"):
            style=RED
        elif url or web_app or cb in ("support:on","support:write","checkjoin") or (cb or "").startswith("ticket:close:"):
            style=GREEN
        else:
            style=BLUE
    kw["style"] = style
    return InlineKeyboardButton(**kw)


def kb(*rows: list[InlineKeyboardButton]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[list(r) for r in rows])


def ist_now() -> datetime:
    return datetime.now(IST)


def ist_today():
    return ist_now().date()


def mention(user_id: int, name: str | None) -> str:
    return f'<a href="tg://user?id={user_id}">{esc((name or "Aspirant")[:40])}</a>'


def mask_name(name: str | None) -> str:
    """Privacy-friendly display name for leaderboards: 'Surendra' -> 'Su••••ra'."""
    n = (name or "Aspirant").strip().split(" ")[0] or "Aspirant"
    n = n[:12]
    if len(n) <= 3:
        return n[0] + "••"
    return n[:2] + "•" * min(4, len(n) - 4) + n[-2:] if len(n) > 4 else n[:2] + "••"


_LINK_MARKERS = ("t.me/+", "joinchat", "has been approved")
_AUTO_DELETE_METHODS = {"SendMessage", "SendPhoto", "SendDocument", "SendVideo", "SendVoice", "SendAudio",
                        "SendAnimation", "SendSticker", "SendVideoNote", "SendPoll", "CopyMessage",
                        "ForwardMessage"}


def _has_access_link(method) -> bool:
    """Messages that carry a group invite link are never auto-deleted (the user must be able to join)."""
    return False     # nothing is exempt: students can re-issue access links from My Courses at any time


class ProtectContentMiddleware(BaseRequestMiddleware):
    """Privacy for every bot message:
      * protected content (no forward / save; Android also blocks screenshots) unless sent to the
        admin or the caller set protect_content explicitly (user ID, promo codes stay copyable);
      * personal-chat messages auto-delete after DM_DELETE_HOURS (default 24h), except messages
        that carry a group invite link."""

    async def __call__(self, make_request, bot, method):
        chat_id = getattr(method, "chat_id", None)
        if PROTECT_CONTENT and hasattr(method, "protect_content"):
            current = method.protect_content
            # None / Default(...) both mean "caller did not decide"; an explicit True/False is respected.
            if current is None or isinstance(current, Default):
                if chat_id != ADMIN_ID:
                    method.protect_content = True
        result = await make_request(bot, method)
        try:
            await self._schedule_delete(method, chat_id, result)
        except Exception:  # never let bookkeeping break a send
            log.exception("auto-delete scheduling failed")
        return result

    @staticmethod
    async def _schedule_delete(method, chat_id, result):
        from config import DM_DELETE_HOURS, ADMIN_FEED_CHAT_ID
        from scheduler import no_auto_delete, schedule_task
        if (DM_DELETE_HOURS <= 0 or getattr(method, "business_connection_id", None) or type(method).__name__ not in _AUTO_DELETE_METHODS
                or not isinstance(chat_id, int) or chat_id <= 0
                or chat_id in (ADMIN_ID, ADMIN_FEED_CHAT_ID) or no_auto_delete.get()
                or _has_access_link(method)):
            return
        result = getattr(result, "result", result)
        message_id = getattr(result, "message_id", None)
        if message_id is None:
            return
        await schedule_task("delete_message", chat_id, message_id,
                            delay_seconds=int(DM_DELETE_HOURS * 3600),
                            dedupe_key=f"delete:{chat_id}:{message_id}")


async def notify_admin(bot: Bot, text: str, reply_markup=None, **kw):
    """Send to the admin. Never raises, never protected (admin must be able to copy codes/IDs)."""
    if not ADMIN_ID:
        return None
    try:
        return await bot.send_message(ADMIN_ID, text, reply_markup=reply_markup,
                                      protect_content=False, **kw)
    except TelegramAPIError as exc:
        log.warning("notify_admin failed: %s", exc)
        return None


async def with_retry(factory, retries: int = 3):
    """Await factory() and transparently wait out Telegram flood-control (RetryAfter)."""
    for attempt in range(retries):
        try:
            return await factory()
        except TelegramRetryAfter as exc:
            if attempt == retries - 1:
                raise
            await asyncio.sleep(min(exc.retry_after, 20) + 0.5)


_bot_username_cache: str | None = None


async def get_bot_username(bot: Bot) -> str:
    """Bot username without a network call on every cold start (cached in memory + DB)."""
    global _bot_username_cache
    if _bot_username_cache:
        return _bot_username_cache
    from database import get_meta, set_meta
    try:
        stored = await get_meta("bot_username")
    except Exception:
        stored = None
    if stored:
        _bot_username_cache = stored
        return stored
    me = await bot.get_me()
    _bot_username_cache = me.username or ""
    try:
        await set_meta("bot_username", _bot_username_cache)
    except Exception:
        pass
    return _bot_username_cache
