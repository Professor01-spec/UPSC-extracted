"""Lean protection layer.

Replaces the old 'enterprise zero-trust' module. Removed on purpose:
  * SQL/RCE/XSS regex scanning (the bot uses parameterised queries; the regex froze ordinary
    users who typed words like 'update', 'select' or '--' and spammed the admin with alerts)
  * honeypot commands, DNS-exfil and token-leak scanners (no real-world value for this bot)
Kept / improved: rate limiting, IP-logger link blocking, DB-backed ban check, backup-channel
gate (private chats only - it used to reply inside every group), admin-only guard and a
throttled global error handler.
"""
import asyncio
import logging
import re
import time
import traceback
from collections import defaultdict
from functools import wraps

from aiogram import BaseMiddleware, Dispatcher
from aiogram.exceptions import TelegramForbiddenError, TelegramBadRequest
from aiogram.types import CallbackQuery, ErrorEvent, Message
from sqlalchemy import update

import feed
from config import ADMIN_ID, BACKUP_CHAT_ID, BACKUP_CHANNEL, DM_DELETE_HOURS
from database import async_session, User, claim_throttle
from sqlalchemy.dialects.postgresql import insert as pg_insert
from tgutil import esc, notify_admin
# Re-exported so older imports keep working.
from scheduler import (  # noqa: F401
    schedule_task, auto_delete_task, auto_delete_payment_proof, process_scheduled_tasks,
)

logger = logging.getLogger(__name__)

BACKUP_CHECK_COOLDOWN_SEC = 30
MAX_MESSAGE_LENGTH = 4096
SEEN_TOUCH_SEC = 1800
BAN_CACHE_SEC = 60

TRACKER_RE = re.compile(
    r"(grabify|iplogger|2no\.co|blasze\.|yip\.su|ip-grabber|whatstheirip|canarytokens|webhook\.site)",
    re.IGNORECASE)

# Commands that must keep working even before the backup channel is joined.
GATE_EXEMPT_COMMANDS = ("/start", "/privacy", "/deletemydata")
# Button taps that must keep working before the join (public / verification flows).
GATE_EXEMPT_CALLBACKS = ("checkjoin", "priv:ask", "priv:yes", "priv:no")

muted_users: dict[int, float] = {}
frozen_users: dict[int, float] = {}
burst_monitor: dict[int, list] = defaultdict(list)
combined_monitor: dict[int, list] = defaultdict(list)
threat_strikes: dict[int, int] = defaultdict(int)
backup_check_cooldown: dict[int, float] = {}
class TTLSet:
    """Membership cache whose entries expire, so a student who left the backup group is re-checked soon."""
    def __init__(self, ttl: float = 300.0):
        self.ttl, self._d = ttl, {}

    def add(self, k):
        self._d[k] = time.time()

    def discard(self, k):
        self._d.pop(k, None)

    def __contains__(self, k):
        t = self._d.get(k)
        return t is not None and time.time() - t < self.ttl

    def __len__(self):
        return len(self._d)

    def clear(self):
        self._d.clear()


joined_cache = TTLSet(300)
ban_cache: dict[int, tuple[bool, float]] = {}
seen_touch: dict[int, float] = {}


def _trim_state():
    for tracker in (burst_monitor, combined_monitor, backup_check_cooldown, threat_strikes,
                    ban_cache, seen_touch):
        if len(tracker) > 5000:
            tracker.clear()
    if len(joined_cache) > 20000:
        joined_cache.clear()


# ------------------------------------------------------------------ admin guard
def admin_only(func):
    """Admin commands are silently ignored for everyone else (no hint that they exist)."""
    @wraps(func)
    async def wrapper(message: Message, *args, **kwargs):
        if not message.from_user or message.from_user.id != ADMIN_ID:
            return None
        return await func(message, *args, **kwargs)
    return wrapper


# ------------------------------------------------------------------ global error handler
_BENIGN = ("message is not modified", "query is too old", "message to edit not found",
           "bot was blocked by the user", "user is deactivated", "message can't be deleted",
           "message to delete not found")


def register_dispatcher_auto_heal(dp: Dispatcher):
    @dp.error()
    async def global_error_handler(event: ErrorEvent):
        exc = event.exception
        text = str(exc)
        if isinstance(exc, (TelegramForbiddenError, TelegramBadRequest)) and any(
                b in text.lower() for b in _BENIGN):
            return True
        logger.error("Unhandled exception: %s\n%s", exc, traceback.format_exc())
        try:
            if await claim_throttle(f"err:{type(exc).__name__}", 300):
                bot = event.update.bot if hasattr(event.update, "bot") else None
                if bot:
                    await notify_admin(
                        bot, f"🚨 <b>Bot error</b> (kept running)\n<code>{esc(text[:300])}</code>",
                        parse_mode="HTML")
        except Exception:
            pass
        return True


# ------------------------------------------------------------------ DB-backed helpers
async def _is_banned(user_id: int) -> bool:
    cached = ban_cache.get(user_id)
    now = time.time()
    if cached and now - cached[1] < BAN_CACHE_SEC:
        return cached[0]
    async with async_session() as session:
        row = await session.get(User, user_id)
        banned = bool(row and row.is_banned)
    ban_cache[user_id] = (banned, now)
    return banned


def forget_ban_cache(user_id: int):
    ban_cache.pop(user_id, None)


async def _touch_user(tg_user):
    user_id = tg_user.id
    now = time.time()
    if now - seen_touch.get(user_id, 0) < SEEN_TOUCH_SEC:
        return
    try:
        from datetime import datetime
        async with async_session() as session:
            profile = dict(username=tg_user.username, first_name=tg_user.first_name,
                           last_seen_at=datetime.utcnow(), legacy_pending=False, bot_blocked=False)
            await session.execute(pg_insert(User).values(id=user_id, **profile)
                                  .on_conflict_do_update(index_elements=[User.id], set_=profile))
            await session.commit()
            seen_touch[user_id] = now
    except Exception:
        pass


async def live_member(bot, uid):
    if uid == ADMIN_ID:
        return True
    if not bot or not BACKUP_CHAT_ID:
        return False
    try:
        member = await bot.get_chat_member(chat_id=BACKUP_CHAT_ID, user_id=uid, request_timeout=4)
    except Exception as exc:
        logger.warning("Channel verification unavailable (%s)", type(exc).__name__)
        return False
    active = member.status in ("member", "administrator", "creator") or (
        member.status == "restricted" and bool(getattr(member, "is_member", False)))
    if not active:
        joined_cache.discard(uid)
        async with async_session.begin() as session:
            await session.execute(update(User).where(User.id == uid, User.has_joined_backup_channel.is_(True))
                                  .values(has_joined_backup_channel=False))
    return active


async def _user_has_joined_backup(bot_instance, user_id, tg_user):
    # Always ask Telegram. The cache only avoids redundant database writes.
    if not await live_member(bot_instance, user_id):
        return False
    if user_id not in joined_cache and user_id != ADMIN_ID:
        async with async_session.begin() as session:
            stmt = pg_insert(User).values(id=user_id, username=tg_user.username, first_name=tg_user.first_name,
                                          has_joined_backup_channel=True)
            await session.execute(stmt.on_conflict_do_update(index_elements=[User.id],
                                  set_={"has_joined_backup_channel": True}))
        joined_cache.add(user_id)
        from engage import credit_referral
        await credit_referral(bot_instance, user_id)
    return True


def _backup_join_keyboard():
    from keyboards import join_channel_kb
    return join_channel_kb(BACKUP_CHANNEL)


GATE_TEXT = ("🔒 <b>Backup channel join karna zaroori hai</b> bot ke features use karne ke liye.\n\n"
             "Join karke neeche button dabao, phir dobara try karo.")


# ------------------------------------------------------------------ middlewares
class PrivateGuardMiddleware(BaseMiddleware):
    """Private-chat messages: ban check, rate limit, tracker links, backup gate, last-seen."""

    async def __call__(self, handler, event: Message, data):
        if not isinstance(event, Message) or not event.from_user or event.from_user.is_bot:
            return await handler(event, data)
        user_id = event.from_user.id
        if event.chat.type != "private":
            if (event.text or "").startswith("/") and user_id != ADMIN_ID:
                if not await live_member(data.get("bot"), user_id):
                    return None
            return await handler(event, data)
        if user_id == ADMIN_ID:
            await feed.touch_admin()
            return await handler(event, data)
        if await _is_banned(user_id):
            return None

        now = time.time()
        if muted_users.get(user_id, 0) > now:
            return None
        if frozen_users.get(user_id, 0) > now:
            return None

        burst_monitor[user_id] = [t for t in burst_monitor[user_id] if now - t < 10] + [now]
        if len(burst_monitor[user_id]) > 8:
            muted_users[user_id] = now + 300
            await event.answer("⚠️ Bahut fast messages. Bot 5 minute ke liye pause hai.")
            return None
        combined_monitor[user_id] = [t for t in combined_monitor[user_id] if now - t < 600] + [now]
        if len(combined_monitor[user_id]) > 40:
            muted_users[user_id] = now + 600
            await event.answer("⚠️ Usage limit cross ho gayi. 10 minute baad try karo.")
            return None
        _trim_state()

        content = event.text or event.caption or ""
        if len(content) > MAX_MESSAGE_LENGTH:
            await event.answer(f"⚠️ Message bahut lamba hai (max {MAX_MESSAGE_LENGTH} characters).")
            return None

        bot = data.get("bot")
        if content and TRACKER_RE.search(content):
            await self._tracker_response(bot, event, user_id)
            return None

        from inbox import accept, is_plain
        state = data.get("raw_state")
        cmd = ((event.text or "").split() or [""])[0].split("@")[0].lower()
        plain = is_plain(event, state)
        if cmd not in ("/start", "/deletemydata"):
            await _touch_user(event.from_user)
        if plain:
            delivered = await accept(event)
            if not delivered:
                return None
            data["inbox_result"] = delivered
        await _observe(event, state, plain)
        if cmd not in GATE_EXEMPT_COMMANDS and not event.successful_payment:
            if not await _user_has_joined_backup(bot, user_id, event.from_user):
                await event.answer(GATE_TEXT, parse_mode="HTML", reply_markup=_backup_join_keyboard())
                return None
        return await handler(event, data)

    @staticmethod
    async def _tracker_response(bot, event: Message, user_id: int):
        threat_strikes[user_id] += 1
        if threat_strikes[user_id] < 2:
            frozen_users[user_id] = time.time() + 1200
            action = "Frozen 20 min"
        else:
            async with async_session() as session:
                await session.execute(update(User).where(User.id == user_id).values(is_banned=True))
                await session.commit()
            forget_ban_cache(user_id)
            action = "Banned (use /unban)"
        await notify_admin(
            bot,
            f"🚨 <b>IP-logger/tracker link blocked</b>\nUser: <code>{user_id}</code> "
            f"@{esc(event.from_user.username or '-')}\nAction: {action}", parse_mode="HTML")


async def _observe(event: Message, raw_state: str | None = None, direct=False) -> None:
    try:
        # Contact and payment-proof flows already forward the message to the admin with action
        # buttons, so the passive feed skips them to avoid duplicates.
        if not direct and not raw_state:
            await feed.log_message(event)
        if DM_DELETE_HOURS > 0:
            await schedule_task("delete_message", event.chat.id, event.message_id,
                                delay_seconds=int(DM_DELETE_HOURS * 3600),
                                dedupe_key=f"delete:{event.chat.id}:{event.message_id}")
    except Exception:
        logger.exception("observe failed")


class CallbackGuardMiddleware(BaseMiddleware):
    """Button taps: same ban + backup gate, but only inside private chats."""

    async def __call__(self, handler, event, data):
        if not isinstance(event, CallbackQuery) or not event.from_user:
            return await handler(event, data)
        user_id = event.from_user.id
        if user_id == ADMIN_ID:
            await feed.touch_admin()
            return await handler(event, data)
        in_private = bool(event.message and event.message.chat.type == "private")
        cb = event.data or ""
        if not in_private:
            banned, member = await asyncio.gather(_is_banned(user_id), live_member(data.get("bot"), user_id))
            if banned or not member:
                return await event.answer("Join the backup channel first", show_alert=True)
            return await handler(event, data)
        if cb not in GATE_EXEMPT_CALLBACKS:
            bot = data.get("bot")
            banned, member = await asyncio.gather(_is_banned(user_id), live_member(bot, user_id))
            if banned:
                return await event.answer()
            if not member:
                await event.answer("पहले backup channel join करें।", show_alert=True)
                if in_private:
                    await event.message.answer(GATE_TEXT, reply_markup=_backup_join_keyboard())
                return None
        elif await _is_banned(user_id):
            return await event.answer()
        await _touch_user(event.from_user)
        result = await handler(event, data)
        if cb not in GATE_EXEMPT_CALLBACKS:
            try:
                await feed.log_tap(event)
            except Exception:
                logger.warning("Tap activity unavailable")
        return result


async def admin_unban_user(target_user_id: int) -> str:
    cleared = []
    for tracker, label in ((frozen_users, "freeze"), (muted_users, "mute")):
        if tracker.pop(target_user_id, None) is not None:
            cleared.append(label)
    threat_strikes.pop(target_user_id, None)
    async with async_session() as session:
        res = await session.execute(update(User).where(User.id == target_user_id).values(is_banned=False))
        await session.commit()
    forget_ban_cache(target_user_id)
    if res.rowcount:
        cleared.append("ban")
    if not cleared:
        return f"ℹ️ User {target_user_id} par koi restriction nahi thi."
    return f"✅ User {target_user_id} unbanned. Cleared: {', '.join(cleared)}."
