"""Group community layer: auto-sync of groups, join/leave tracking, welcome + retention DMs,
spam clean-up, group->admin relay with identity-hidden replies, admin removal tools,
daily group posts (countdown / quiz / leaderboard) and quiz scoring.

Everything is automatic. The admin only receives alerts and can act with one tap."""
import logging
import re
import time
from datetime import datetime, timedelta

from aiogram import BaseMiddleware, Bot, F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.exceptions import TelegramAPIError, TelegramMigrateToChat
from aiogram.types import CallbackQuery, ChatMemberUpdated, Message, PollAnswer
from datetime import datetime
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

import ai
import countdown as cd
from config import ADMIN_ID, GROUP_MODERATION
from database import (
    async_session, ConnectedChat, GroupDay, GroupEvent, QuizPoll, QuizAnswer, User,
    claim_throttle, get_meta, set_meta,
)
from scheduler import auto_delete_task, schedule_task
from security import TRACKER_RE
from tgutil import (
    GREEN, BLUE, RED, btn, kb, esc, ist_today, mention, get_bot_username, notify_admin, with_retry,
)

log = logging.getLogger(__name__)
GROUP_TYPES = {"group", "supergroup", "channel"}
router = Router(name="community")

INVITE_RE = re.compile(r"(t\.me/\+|t\.me/joinchat|telegram\.(me|dog)/joinchat)", re.IGNORECASE)
MEMBER_STATUSES = {"member", "administrator", "creator", "restricted"}
RELAY_PER_MINUTE = 25

_seen_chat: dict[int, float] = {}
_admin_cache: dict[tuple[int, int], tuple[bool, float]] = {}
_relay_bucket: dict[int, int] = {}


# ================================================================ chat registry (auto-sync)
async def upsert_chat(chat_id: int, title: str | None, ctype: str | None, *,
                      is_admin: bool | None = None, is_active: bool = True) -> None:
    now = datetime.utcnow()
    values = dict(id=chat_id, type=ctype, title=(title or "")[:255] or None, is_active=is_active,
                  updated_at=now, added_at=now)
    update_cols = dict(type=ctype, is_active=is_active, updated_at=now)
    if title:
        update_cols["title"] = title[:255]
    if is_admin is not None:
        values["is_admin"] = is_admin
        update_cols["is_admin"] = is_admin
    stmt = pg_insert(ConnectedChat).values(**values).on_conflict_do_update(
        index_elements=[ConnectedChat.id], set_=update_cols)
    async with async_session() as session:
        await session.execute(stmt)
        await session.commit()


async def active_chat_ids(only_groups: bool = True) -> list[int]:
    async with async_session() as session:
        q = select(ConnectedChat.id).where(ConnectedChat.is_active.is_(True))
        if only_groups:
            q = q.where(ConnectedChat.type.in_(["group", "supergroup"]))
        return [r[0] for r in (await session.execute(q)).all()]


async def _chat_title(chat_id: int) -> str:
    async with async_session() as session:
        row = await session.get(ConnectedChat, chat_id)
        return (row.title if row and row.title else str(chat_id))


async def _log_event(chat_id: int, user_id: int | None, event: str) -> None:
    async with async_session() as session:
        session.add(GroupEvent(chat_id=chat_id, user_id=user_id, event=event))
        await session.commit()


async def _flag_on(key: str, default: bool = True) -> bool:
    value = await get_meta(key)
    return default if value is None else value == "on"


class GroupTrackerMiddleware(BaseMiddleware):
    """Any message in a group/channel registers it (title refreshed at most hourly).
    This is how groups added long ago (before a database change) re-appear automatically."""

    async def __call__(self, handler, event, data):
        chat = getattr(event, "chat", None)
        if chat is not None and chat.type in GROUP_TYPES:
            now = time.monotonic()
            last = _seen_chat.get(chat.id)
            if last is None or now - last > 3600:
                _seen_chat[chat.id] = now
                try:
                    await upsert_chat(chat.id, chat.title, chat.type, is_active=True)
                except Exception:
                    log.exception("group tracker upsert failed")
        return await handler(event, data)


# ================================================================ bot added / removed / promoted
@router.my_chat_member(F.chat.type.in_(GROUP_TYPES))
async def on_bot_status(event: ChatMemberUpdated, bot: Bot):
    status = event.new_chat_member.status
    chat = event.chat
    admin = status in ("administrator", "creator")
    active = status not in ("left", "kicked")
    await upsert_chat(chat.id, chat.title, chat.type, is_admin=admin, is_active=active)
    label = {"administrator": "🟢 Bot admin bana", "creator": "🟢 Bot admin bana",
             "member": "🟡 Bot member bana (admin nahi)", "restricted": "🟡 Bot restricted hai",
             "left": "🔴 Bot nikal gaya", "kicked": "🔴 Bot remove ho gaya"}.get(status, status)
    await notify_admin(bot, f"{label}\n📍 <b>{esc(chat.title or str(chat.id))}</b> "
                            f"(<code>{chat.id}</code>)", parse_mode="HTML")


@router.my_chat_member(F.chat.type == "private")
async def on_private_block(event: ChatMemberUpdated):
    """User blocked / unblocked the bot -> keep broadcasts clean and cheap."""
    blocked = event.new_chat_member.status in ("kicked", "left")
    async with async_session() as session:
        await session.execute(update(User).where(User.id == event.chat.id).values(bot_blocked=blocked))
        await session.commit()


# ================================================================ member join / leave
@router.chat_member(F.chat.type.in_({"group", "supergroup"}))
async def on_member_change(event: ChatMemberUpdated, bot: Bot):
    user = event.new_chat_member.user
    if user.is_bot:
        return
    old, new = event.old_chat_member.status, event.new_chat_member.status
    was_in = old in MEMBER_STATUSES and not (old == "restricted" and not getattr(event.old_chat_member, "is_member", True))
    now_in = new in MEMBER_STATUSES and not (new == "restricted" and not getattr(event.new_chat_member, "is_member", True))
    chat = event.chat
    await upsert_chat(chat.id, chat.title, chat.type, is_active=True)
    alerts = await _flag_on("alerts_membership")

    if now_in and not was_in:
        await _log_event(chat.id, user.id, "join")
        from community_extra import captcha_challenge, get_settings, raid_check
        raid = await raid_check(bot, chat.id)
        if raid:
            try:      # raid protection: newcomers cannot post for their first 30 minutes
                await bot.restrict_chat_member(chat.id, user.id, permissions={"can_send_messages": False},
                                               until_date=datetime.utcnow() + timedelta(minutes=30))
            except TelegramAPIError:
                pass
        if alerts:
            via = " · via invite link" if event.invite_link else ""
            await notify_admin(
                bot, f"➕ <b>Joined</b>: {esc(user.full_name)} "
                     f"{'@' + user.username if user.username else ''} <code>{user.id}</code>\n"
                     f"📍 {esc(chat.title or '')}{via}", parse_mode="HTML",
                reply_markup=kb([btn("👢 Remove", f"gm:kick:{chat.id}:{user.id}", style=RED)]))
        if not raid:
            if (await get_settings(chat.id)).captcha:
                await captcha_challenge(bot, chat, user)
            else:
                await _send_welcome(bot, chat, user)

    elif was_in and not now_in:
        self_left = event.from_user.id == user.id
        await _log_event(chat.id, user.id, "leave" if self_left else "removed")
        if alerts and event.from_user.id != bot.id:
            who = "left" if self_left else f"removed by {esc(event.from_user.full_name)}"
            await notify_admin(
                bot, f"➖ <b>{'Left' if self_left else 'Removed'}</b>: {esc(user.full_name)} "
                     f"{'@' + user.username if user.username else ''} <code>{user.id}</code>\n"
                     f"📍 {esc(chat.title or '')} · {who}", parse_mode="HTML")
        if self_left:
            await _retention_dm(bot, chat, user)


async def _send_welcome(bot: Bot, chat, user) -> None:
    if not await claim_throttle(f"welcome:{chat.id}", 30):   # raid / mass-join protection
        return
    username = await get_bot_username(bot)
    p = cd.parts()
    days = f"⏳ Prelims me <b>{p['days']} din</b> baaki." if not p["over"] else "🏁 Prelims ho chuka. Mains par focus!"
    text = (f"👋 Welcome {mention(user.id, user.first_name)}!\n\n"
            f"{days}\n"
            "🟢 Roz 7 AM countdown · 📝 8 PM quiz · 🔥 Streak · 🏆 Leaderboard\n"
            "Group rules: /rules · Neeche button se bot start karo.")
    try:
        sent = await bot.send_message(
            chat.id, text, parse_mode="HTML", disable_web_page_preview=True,
            reply_markup=kb([btn("🤖 Bot start karo", url=f"https://t.me/{username}?start=streak", style=GREEN),
                             btn("📅 Countdown", "cd:refresh", style=BLUE)]))
        await schedule_task("delete_message", chat.id, sent.message_id, delay_seconds=180,
                            dedupe_key=f"delete:{chat.id}:{sent.message_id}")
    except TelegramAPIError as exc:
        log.info("welcome failed in %s: %s", chat.id, exc)


async def _retention_dm(bot: Bot, chat, user) -> None:
    """Friendly nudge to someone who left a group (only possible if they ever started the bot)."""
    async with async_session() as session:
        u = await session.get(User, user.id)
        row = await session.get(ConnectedChat, chat.id)
    if not u or u.bot_blocked or u.is_banned:
        return
    if not await claim_throttle(f"leave:{chat.id}:{user.id}", 7 * 86400):
        return
    link = f"https://t.me/{chat.username}" if chat.username else (row.invite_link if row else None)
    if not link:
        try:
            created = await bot.create_chat_invite_link(chat.id, name="Rejoin")
            link = created.invite_link
            async with async_session() as session:
                await session.execute(update(ConnectedChat).where(ConnectedChat.id == chat.id)
                                      .values(invite_link=link))
                await session.commit()
        except TelegramAPIError:
            link = None
    p = cd.parts()
    left = f"Prelims me sirf <b>{p['days']} din</b> baaki hain." if not p["over"] else "Mains ki taiyari saath karte hain."
    text = (f"😔 <b>{esc(user.first_name or 'Aspirant')}</b>, aapne <b>{esc(chat.title or 'group')}</b> chhod diya.\n\n"
            f"{left} Group me roz quiz, streak leaderboard aur doubt discussion hota hai. "
            "Aapka saath padhna group ko aur strong banata hai. 💪\n\nWapas aana chaho to ek tap me:")
    rows = []
    if link:
        rows.append([btn("🔙 Wapas Join karo", url=link, style=GREEN)])
    rows.append([btn("🔥 Streak shuru karo", "streak:open", style=BLUE),
                 btn("📅 Countdown", "cd:refresh", style=BLUE)])
    try:
        await bot.send_message(user.id, text, parse_mode="HTML", reply_markup=kb(*rows),
                               disable_web_page_preview=True)
    except TelegramAPIError:
        async with async_session() as session:
            await session.execute(update(User).where(User.id == user.id).values(bot_blocked=True))
            await session.commit()


# ================================================================ group messages
async def _is_group_admin(bot: Bot, chat_id: int, user_id: int) -> bool:
    key = (chat_id, user_id)
    cached = _admin_cache.get(key)
    if cached and time.monotonic() - cached[1] < 600:
        return cached[0]
    try:
        member = await bot.get_chat_member(chat_id, user_id)
        is_admin = member.status in ("administrator", "creator")
    except TelegramAPIError:
        is_admin = True  # when unsure, never punish
    if len(_admin_cache) > 5000:
        _admin_cache.clear()
    _admin_cache[key] = (is_admin, time.monotonic())
    return is_admin


@router.message(F.chat.type.in_({"group", "supergroup"}),
                F.new_chat_members | F.left_chat_member)
async def clean_service_messages(message: Message, bot: Bot):
    """Join/leave 'service' lines clutter groups; the welcome message replaces them."""
    if GROUP_MODERATION:
        try:
            await message.delete()
        except TelegramAPIError:
            pass


@router.message(F.chat.type.in_({"group", "supergroup"}), F.migrate_to_chat_id)
async def on_migrate(message: Message):
    await migrate_chat(message.chat.id, message.migrate_to_chat_id, message.chat.title)


async def migrate_chat(old_id: int, new_id: int, title: str | None) -> None:
    await upsert_chat(old_id, title, "group", is_active=False)
    await upsert_chat(new_id, title, "supergroup", is_active=True)


@router.message(F.chat.type.in_({"group", "supergroup"}), F.text.startswith("/countdown"))
async def group_countdown(message: Message, bot: Bot):
    if not await claim_throttle(f"gcd:{message.chat.id}", 120):
        return
    username = await get_bot_username(bot)
    await message.answer(cd.countdown_text(None, greeting=False), parse_mode="HTML",
                         reply_markup=cd.countdown_group_kb(username))


@router.message(F.chat.type.in_({"group", "supergroup"}))
async def on_group_message(message: Message, bot: Bot):
    user = message.from_user
    if not user or user.is_bot or message.sender_chat:
        return
    if user.id == ADMIN_ID:
        return
    text = message.text or message.caption or ""

    bump(message.chat.id, "messages")
    from community_extra import flood_check, get_settings, link_violation, record_author
    if len(text) >= 25 and not text.startswith("/"):
        await record_author(message.chat.id, message.message_id, user.id)
    if GROUP_MODERATION and not await _is_group_admin(bot, message.chat.id, user.id):
        if flood_check(message.chat.id, user.id, text):
            bump(message.chat.id, "flagged")
            try:
                await message.delete()
            except TelegramAPIError:
                pass
            if await claim_throttle(f"floodmute:{message.chat.id}:{user.id}", 600):
                try:
                    await bot.restrict_chat_member(message.chat.id, user.id, permissions={"can_send_messages": False},
                                                   until_date=datetime.utcnow() + timedelta(minutes=10))
                    note = await bot.send_message(message.chat.id, f"{mention(user.id, user.first_name)} is muted for 10 minutes (flooding).",
                                                  parse_mode="HTML")
                    await auto_delete_task(bot, message.chat.id, note.message_id, delay_hours=0.02)
                except TelegramAPIError:
                    pass
            return
        if text and link_violation(text, (await get_settings(message.chat.id)).linkpolicy):
            bump(message.chat.id, "flagged")
            await _handle_spam(bot, message, text, reason="link policy")
            return
    # 1) spam clean-up: invite links / IP-logger links from non-admins
    if GROUP_MODERATION and text and (INVITE_RE.search(text) or TRACKER_RE.search(text)):
        if not await _is_group_admin(bot, message.chat.id, user.id):
            bump(message.chat.id, "flagged")
            await _handle_spam(bot, message, text, reason="link")
            return

    # 1b) AI: delete spam/abuse, discourage off-topic chatter, answer relevant questions
    if GROUP_MODERATION and text and len(text) >= 8 and not text.startswith("/") and ai.ai_available():
        if await _ai_moderate(bot, message, text):
            return

    # 2) relay to admin (identity-safe: the admin answers through the bot)
    if await _flag_on("relay_groups"):
        await _relay(bot, message, text)


_counters: dict[tuple[int, str], list[int]] = {}


def bump(chat_id: int, field: str) -> None:
    key = (chat_id, ist_today().isoformat())
    rec = _counters.setdefault(key, [0, 0, 0, 0])
    rec[("messages", "relevant", "offtopic", "flagged").index(field)] += 1


async def flush_counters() -> None:
    """Write the in-memory per-group counters to the database (called by the background worker)."""
    items, _counters_copy = list(_counters.items()), None
    _counters.clear()
    if not items:
        return
    async with async_session() as s:
        for (chat_id, day), (m, r, o, f) in items:
            stmt = pg_insert(GroupDay).values(chat_id=chat_id, day=datetime.fromisoformat(day).date(),
                                              messages=m, relevant=r, offtopic=o, flagged=f)
            stmt = stmt.on_conflict_do_update(index_elements=[GroupDay.chat_id, GroupDay.day], set_={
                "messages": GroupDay.messages + m, "relevant": GroupDay.relevant + r,
                "offtopic": GroupDay.offtopic + o, "flagged": GroupDay.flagged + f})
            await s.execute(stmt)
        await s.commit()


async def _ai_moderate(bot: Bot, message: Message, text: str) -> bool:
    """True when the message was removed (so it is not relayed)."""
    chat, user = message.chat, message.from_user
    if await _is_group_admin(bot, chat.id, user.id):
        return False
    if not await claim_throttle(f"clf:{chat.id}", 1):          # sampling keeps AI cost bounded in busy groups
        return False
    from community_extra import get_settings
    verdict = await ai.classify_group_message(text, (await get_settings(chat.id)).focus or "")
    if not verdict:
        return False
    label = verdict["label"]
    if label in ("spam", "abuse"):
        bump(chat.id, "flagged")
        await _handle_spam(bot, message, text, reason=label)
        return True
    if label == "offtopic":
        bump(chat.id, "offtopic")
        await _log_event(chat.id, user.id, "offtopic")
        since = datetime.utcnow() - timedelta(hours=24)
        async with async_session() as session:
            n = (await session.execute(select(func.count()).select_from(GroupEvent).where(
                GroupEvent.chat_id == chat.id, GroupEvent.user_id == user.id, GroupEvent.event == "offtopic",
                GroupEvent.created_at >= since))).scalar_one()
        try:
            if n >= 3:
                await bot.restrict_chat_member(chat.id, user.id, permissions={"can_send_messages": False},
                                               until_date=datetime.utcnow() + timedelta(hours=1))
                note = f"{mention(user.id, user.first_name)} is muted for 1 hour for repeated off-topic messages."
            elif await claim_throttle(f"offnote:{chat.id}:{user.id}", 600):
                note = f"{mention(user.id, user.first_name)}, please keep the discussion relevant to exam preparation."
            else:
                return False
            warn = await bot.send_message(chat.id, note, parse_mode="HTML")
            await auto_delete_task(bot, chat.id, warn.message_id, delay_hours=0.02)
        except TelegramAPIError:
            pass
        return False
    if label == "relevant_question":
        bump(chat.id, "relevant")
        reply = (verdict.get("reply") or "").strip()
        if reply and await claim_throttle(f"gans:{chat.id}:{user.id}", 90) and await claim_throttle(f"gchat:{chat.id}", 20):
            try:
                await message.reply(ai.to_html(reply[:700]) + "\n\n<i>Verify important facts from standard sources.</i>",
                                    parse_mode="HTML", disable_web_page_preview=True)
            except TelegramAPIError:
                pass
        return False
    bump(chat.id, "relevant")
    return False


async def _handle_spam(bot: Bot, message: Message, text: str, reason: str = "link") -> None:
    chat, user = message.chat, message.from_user
    try:
        await message.delete()
    except TelegramAPIError:
        pass
    await _log_event(chat.id, user.id, "strike")
    since = datetime.utcnow() - timedelta(hours=24)
    async with async_session() as session:
        strikes = (await session.execute(
            select(func.count()).select_from(GroupEvent).where(
                GroupEvent.chat_id == chat.id, GroupEvent.user_id == user.id,
                GroupEvent.event == "strike", GroupEvent.created_at >= since))).scalar_one()
    action = f"strike {strikes}/3"
    # A spam bot hits several groups quickly: remove it everywhere instead of waiting for admin action.
    async with async_session() as session:
        spread = (await session.execute(select(func.count(func.distinct(GroupEvent.chat_id))).where(
            GroupEvent.user_id == user.id, GroupEvent.event == "strike", GroupEvent.created_at >= since))).scalar_one()
    if spread >= 3:
        done, _, _ = await remove_user_from_chats(bot, user.id, await active_chat_ids(True), permanent=True)
        await notify_admin(bot, f"Spammer banned from {len(done)} groups automatically: {esc(user.full_name)} "
                                f"<code>{user.id}</code>", parse_mode="HTML")
        return
    if strikes >= 3:
        try:
            await bot.restrict_chat_member(
                chat.id, user.id, permissions={"can_send_messages": False},
                until_date=datetime.utcnow() + timedelta(hours=24))
            action = "muted 24h"
        except TelegramAPIError as exc:
            action = f"strike 3/3 (mute failed: {str(exc)[:40]})"
    try:
        warn = await bot.send_message(
            chat.id, f"{mention(user.id, user.first_name)}, your message was removed ({reason}; {action}).",
            parse_mode="HTML")
        await auto_delete_task(bot, chat.id, warn.message_id, delay_hours=0.02)
    except TelegramAPIError:
        pass
    if await claim_throttle(f"spamalert:{chat.id}:{user.id}", 600):
        await notify_admin(
            bot, f"🧹 <b>Spam removed</b> ({action})\n👤 {esc(user.full_name)} <code>{user.id}</code>\n"
                 f"📍 {esc(chat.title or '')}\n<code>{esc(text[:200])}</code>", parse_mode="HTML",
            reply_markup=kb([btn("🚫 Ban", f"gm:ban:{chat.id}:{user.id}", style=RED)]))


async def _relay(bot: Bot, message: Message, text: str) -> None:
    minute = int(time.time() // 60)
    _relay_bucket[minute] = _relay_bucket.get(minute, 0) + 1
    for old in [m for m in _relay_bucket if m < minute - 2]:
        _relay_bucket.pop(old, None)
    if _relay_bucket[minute] > RELAY_PER_MINUTE:
        if await claim_throttle("relay_overflow", 300):
            await notify_admin(bot, "⏸ Group relay ek minute me limit cross kar gaya, kuch messages skip ho rahe hain. "
                                    "Band karne ke liye: /relay off")
        return
    user, chat = message.from_user, message.chat
    body = esc(text[:700]) if text else f"<i>[{message.content_type}]</i>"
    uname = f" @{user.username}" if user.username else ""
    out = (f"💬 <b>{esc(chat.title or str(chat.id))}</b>\n"
           f"👤 {esc(user.full_name)}{uname} · <code>{user.id}</code>\n\n{body}\n\n"
           f"<code>g:{chat.id}:{message.message_id}</code>")
    await notify_admin(
        bot, out, parse_mode="HTML", disable_web_page_preview=True,
        reply_markup=kb([btn("🗑 Delete", f"gm:del:{chat.id}:{message.message_id}", style=RED),
                         btn("👢 Remove", f"gm:kick:{chat.id}:{user.id}", style=RED),
                         btn("🚫 Ban", f"gm:ban:{chat.id}:{user.id}", style=RED)]))


# ================================================================ admin: reply into the group
@router.message(F.chat.type == "private", F.from_user.id == ADMIN_ID, F.reply_to_message)
async def admin_reply_into_group(message: Message, bot: Bot):
    """Admin replies to a relayed message -> the BOT posts the reply in that group
    (so the admin's account is never exposed)."""
    src = message.reply_to_message.text or message.reply_to_message.caption or ""
    if not message.reply_to_message.from_user or message.reply_to_message.from_user.id != bot.id:
        raise SkipHandler()
    m = re.search(r"\ng:(-\d+):(\d+)\Z", src)
    if not m:
        raise SkipHandler()
    chat_id, msg_id = int(m.group(1)), int(m.group(2))
    try:
        if message.text:
            await bot.send_message(chat_id, message.text, reply_to_message_id=msg_id,
                                   allow_sending_without_reply=True)
        else:
            await bot.copy_message(chat_id, message.chat.id, message.message_id,
                                   reply_to_message_id=msg_id, allow_sending_without_reply=True)
        await message.answer("✅ Group me bot ki taraf se reply bhej diya.")
    except TelegramAPIError as exc:
        await message.answer(f"❌ Reply fail: {esc(str(exc)[:150])}")


# ================================================================ admin: moderation buttons
async def remove_user_from_chats(bot: Bot, user_id: int, chat_ids: list[int], permanent: bool = False):
    """Remove (or permanently ban) a user from the given chats. Returns (done, skipped, failed)."""
    import asyncio
    sem = asyncio.Semaphore(6)
    done, skipped, failed = [], [], []

    async def one(cid: int):
        async with sem:
            try:
                if not permanent:
                    member = await with_retry(lambda: bot.get_chat_member(cid, user_id))
                    if member.status in ("left", "kicked"):
                        skipped.append(cid)
                        return
                await with_retry(lambda: bot.ban_chat_member(cid, user_id))
                if not permanent:
                    await bot.unban_chat_member(cid, user_id, only_if_banned=True)  # remove, can rejoin
                done.append(cid)
                await _log_event(cid, user_id, "removed")
            except TelegramAPIError as exc:
                failed.append((cid, str(exc)[:70]))

    await asyncio.gather(*[one(c) for c in chat_ids])
    return done, skipped, failed


@router.callback_query(F.data.startswith("gm:"), F.from_user.id == ADMIN_ID)
async def cb_group_moderation(call: CallbackQuery, bot: Bot):
    _, action, chat_id, target = call.data.split(":")
    chat_id, target = int(chat_id), int(target)
    try:
        if action == "del":
            await bot.delete_message(chat_id, target)
            note = "🗑 Message delete ho gaya"
        elif action == "kick":
            done, skipped, failed = await remove_user_from_chats(bot, target, [chat_id])
            note = "👢 User remove ho gaya" if done else (
                "ℹ️ User group me nahi hai" if skipped else f"❌ {failed[0][1] if failed else 'fail'}")
        elif action == "ban":
            done, _, failed = await remove_user_from_chats(bot, target, [chat_id], permanent=True)
            note = "🚫 User ban ho gaya" if done else f"❌ {failed[0][1] if failed else 'fail'}"
        else:
            note = "?"
        await call.answer(note, show_alert=False)
        if note[0] in "🗑👢🚫":
            try:
                await call.message.edit_reply_markup(reply_markup=None)
            except TelegramAPIError:
                pass
    except TelegramAPIError as exc:
        await call.answer(f"❌ {str(exc)[:150]}", show_alert=True)


@router.callback_query(F.data.startswith("gm:"))
async def cb_group_moderation_denied(call: CallbackQuery):
    await call.answer()  # silently ignore non-admins


# ================================================================ quiz scoring
@router.poll_answer()
async def on_poll_answer(answer: PollAnswer):
    if not answer.option_ids or not answer.user:
        return
    async with async_session() as session:
        poll = await session.get(QuizPoll, answer.poll_id)
        if not poll:
            return
        from engage import week_key
        stmt = pg_insert(QuizAnswer).values(
            poll_id=answer.poll_id, user_id=answer.user.id,
            is_correct=(answer.option_ids[0] == poll.correct_option),
            week_key=week_key(), name=(answer.user.first_name or "")[:60] or None,
        ).on_conflict_do_nothing()
        await session.execute(stmt)
        await session.commit()


# ================================================================ daily group posts
async def send_group_post(bot: Bot, chat_id: int, payload: dict) -> None:
    kind = payload.get("kind")
    username = await get_bot_username(bot)
    try:
        if kind == "countdown":
            sent = await bot.send_message(
                chat_id, cd.countdown_text("Aspirants"), parse_mode="HTML",
                reply_markup=cd.countdown_group_kb(username), disable_web_page_preview=True)
            await auto_delete_task(bot, chat_id, sent.message_id, delay_hours=20)
            await set_meta(f"cd_msg:{chat_id}", f"{sent.message_id}|{ist_today().isoformat()}")
            try:   # pinned silently; deleting the message next day unpins it automatically
                await bot.pin_chat_message(chat_id, sent.message_id, disable_notification=True)
            except TelegramAPIError:
                pass
        elif kind == "discuss":
            from community_extra import discussion_for
            sent = await bot.send_message(
                chat_id, f"<b>Today's discussion</b>\n{esc(discussion_for(ist_today()))}", parse_mode="HTML",
                reply_markup=kb([btn("Start Bot", url=f"https://t.me/{username}?start=start", style=GREEN)]))
            await auto_delete_task(bot, chat_id, sent.message_id, delay_hours=22)
        elif kind == "helper_top":
            from community_extra import _name_map, top_helper_today
            row = await top_helper_today(chat_id)
            if row:
                names = await _name_map([row[0]])
                sent = await bot.send_message(
                    chat_id, f"<b>Top helper today</b>\n{mention(row[0], names.get(row[0]) or 'Member')} · {row[1]} thank-you reaction(s). "
                             "React 👍 to answers that help you.", parse_mode="HTML")
                await auto_delete_task(bot, chat_id, sent.message_id, delay_hours=22)
        elif kind == "new_course":
            sent = await bot.send_message(
                chat_id, f"<b>New course</b>\n{esc(payload.get('name', ''))}" + (f" · Rs {payload['price']}" if payload.get("price") else ""),
                parse_mode="HTML", reply_markup=kb([btn("View course", url=f"https://t.me/{username}?start=buy_{payload.get('course_id')}", style=GREEN)]))
            await auto_delete_task(bot, chat_id, sent.message_id, delay_hours=24)
        elif kind == "mains_q":
            from mains_bank import question_for_day
            sent = await bot.send_message(
                chat_id, f"✍️ <b>Aaj ka Answer Writing</b>\n\n{esc(question_for_day(ist_today()))}\n\n"
                         "💡 Apna answer bot me bhejo, AI turant feedback dega. Comments me discuss karo!",
                parse_mode="HTML",
                reply_markup=kb([btn("✍️ AI se feedback lo", url=f"https://t.me/{username}?start=evaluate", style=GREEN)]))
            await auto_delete_task(bot, chat_id, sent.message_id, delay_hours=22)
        elif kind == "pyq_quiz":
            from pyq import send_quiz
            markup = kb([btn("Start Bot", url=f"https://t.me/{username}?start=start", style=GREEN)])
            await send_quiz(bot, chat_id, chat_id, 1, payload.get("subject"), markup)
        elif kind == "leaderboard":
            from engage import leaderboard_text
            sent = await bot.send_message(
                chat_id, await leaderboard_text(None), parse_mode="HTML",
                reply_markup=kb([btn("🔥 Check-in karo", url=f"https://t.me/{username}?start=streak", style=GREEN)]))
            await auto_delete_task(bot, chat_id, sent.message_id, delay_hours=22)
    except TelegramMigrateToChat as exc:
        await migrate_chat(chat_id, exc.migrate_to_chat_id, None)
        await send_group_post(bot, exc.migrate_to_chat_id, payload)


MEMBER_MILESTONES = (50, 100, 250, 500, 1000, 2500, 5000, 10000, 25000, 50000, 100000)


async def _celebrate_members(bot: Bot, chat_id: int, title: str | None) -> None:
    """Post a small celebration when a group crosses a member milestone (once per milestone)."""
    try:
        count = await bot.get_chat_member_count(chat_id)
    except TelegramAPIError:
        return
    last = int(await get_meta(f"members_ms:{chat_id}", "0") or 0)
    reached = max((m for m in MEMBER_MILESTONES if m <= count), default=0)
    if reached > last:
        await set_meta(f"members_ms:{chat_id}", str(reached))
        if last > 0:        # first observation only records the baseline
            try:
                sent = await bot.send_message(
                    chat_id, f"🎉 <b>{reached} members ho gaye!</b>\nSaath padhne wale sabhi aspirants ko badhai. "
                             "Dost ko invite karo, ye community aur badi banayenge! 🚀", parse_mode="HTML")
                await auto_delete_task(bot, chat_id, sent.message_id, delay_hours=22)
            except TelegramAPIError:
                pass


# ================================================================ group health check (auto, daily)
async def verify_chats(bot: Bot) -> dict:
    """Verify every known group/channel with Telegram; refresh admin/active flags."""
    import asyncio
    async with async_session() as session:
        rows = (await session.execute(select(ConnectedChat).where(ConnectedChat.is_active.is_(True)))).scalars().all()
    ids = [(r.id, r.title) for r in rows]
    result = {"checked": len(ids), "admin": 0, "member_only": 0, "gone": [], "lost_admin": []}
    sem = asyncio.Semaphore(6)

    async def one(cid: int, title: str | None):
        async with sem:
            try:
                member = await with_retry(lambda: bot.get_chat_member(cid, bot.id))
                admin = member.status in ("administrator", "creator")
                active = member.status not in ("left", "kicked")
                if active:
                    result["admin" if admin else "member_only"] += 1
                    await _celebrate_members(bot, cid, title)
                    if not admin:
                        result["lost_admin"].append(title or str(cid))
                else:
                    result["gone"].append(title or str(cid))
                async with async_session() as session:
                    await session.execute(update(ConnectedChat).where(ConnectedChat.id == cid).values(
                        is_admin=admin, is_active=active, updated_at=datetime.utcnow()))
                    await session.commit()
            except TelegramMigrateToChat as exc:
                await migrate_chat(cid, exc.migrate_to_chat_id, title)
            except TelegramAPIError as exc:
                if "chat not found" in str(exc).lower() or "kicked" in str(exc).lower():
                    result["gone"].append(title or str(cid))
                    async with async_session() as session:
                        await session.execute(update(ConnectedChat).where(ConnectedChat.id == cid)
                                              .values(is_active=False, is_admin=False, updated_at=datetime.utcnow()))
                        await session.commit()

    await asyncio.gather(*[one(c, t) for c, t in ids])
    return result
